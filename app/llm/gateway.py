"""The only code that talks to LLM providers. Every provider is OpenAI-compatible, so one SDK
serves them all; only the base URL and key differ.

Failure policy: the SDK retries 429 / 5xx / timeouts / connection errors with exponential
backoff (honouring Retry-After). If a provider still fails *before the first token*, the next
route (the fallback provider) is tried. After the first token there is no fallback: the
caller gets LlmStreamInterruptedError, because half an answer can't be spliced onto another.

Structured output (generate_json): strict JSON schema from a Pydantic model, validated on
receipt. Output that fails validation gets one repair retry on the same route; provider
failures move on to the next route.
"""

import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Any, Literal

import httpx
import openai
import structlog
from openai import OpenAI
from pydantic import BaseModel, ValidationError

from app.core.config import Settings, get_settings
from app.core.errors import LlmUnavailableError

log = structlog.get_logger(__name__)

PROVIDER_BASE_URLS: dict[str, str | None] = {
    "openai": None,  # SDK default
    "groq": "https://api.groq.com/openai/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
}
SDK_MAX_RETRIES = 2
CHAT_MAX_OUTPUT_TOKENS = 4096  # reasoning models count their hidden reasoning in this too
JSON_MAX_OUTPUT_TOKENS = 32_000  # a whole persona draft, plus hidden reasoning
JSON_REPAIR_RETRIES = 1
_REPAIR_ERRORS_SHOWN = 5
_PROVIDER_ERRORS = (openai.OpenAIError, httpx.HTTPError)
NO_PROVIDER_MESSAGE = (
    "No language model is configured. Set GEMINI_API_KEY, OPENROUTER_API_KEY, OPENAI_API_KEY "
    "or GROQ_API_KEY in .env."
)

ChatMessages = Sequence[dict[str, str]]
JsonProfile = Literal["builder", "reader", "interview"]


@dataclass(frozen=True)
class Route:
    provider: str
    model: str
    reasoning_effort: str  # "" = parameter not sent
    timeout: float | None = None  # None = the client's default (LLM_TIMEOUT_SECONDS)


class LlmStreamInterruptedError(Exception):
    """The provider failed after the answer had started streaming."""


class _EmptyAnswerError(Exception):
    """The stream ended without a single token of answer text."""


class _UnusableOutputError(Exception):
    """The model refused, or returned no structured content."""


def request_options(route: Route, *, structured: bool) -> dict[str, Any]:
    """Provider-specific request parameters. OpenRouter takes reasoning as an object, and for
    structured output must only route to hosts that honour the JSON schema."""
    if route.provider != "openrouter":
        return {"reasoning_effort": route.reasoning_effort} if route.reasoning_effort else {}
    extra: dict[str, Any] = {}
    if route.reasoning_effort:
        extra["reasoning"] = {"effort": route.reasoning_effort}
    if structured:
        extra["provider"] = {"require_parameters": True}
    return {"extra_body": extra} if extra else {}


_NO_CREDIT_CODES = {"insufficient_quota", "credit_balance_exhausted", "billing_hard_limit_reached"}


@dataclass(frozen=True)
class _Failure:
    provider: str
    reason: str
    needs_fixing: bool  # waiting won't help: the account or key must be fixed


def _failure(provider: str, exc: Exception) -> _Failure:
    """A short, safe explanation of why a provider failed, for the admin."""
    if isinstance(exc, openai.APIStatusError):
        # OpenRouter answers 402 Payment Required when the account has no credit.
        if {exc.code, exc.type} & _NO_CREDIT_CODES or exc.status_code == 402:
            return _Failure(provider, "no credit left on the account", True)
        if isinstance(exc, openai.RateLimitError):
            return _Failure(provider, "rate limit reached", False)
        if isinstance(exc, openai.AuthenticationError | openai.PermissionDeniedError):
            return _Failure(provider, "API key rejected", True)
        if isinstance(exc, openai.NotFoundError):
            return _Failure(provider, "model not found", True)
        return _Failure(provider, f"error {exc.status_code}", False)
    if isinstance(exc, openai.APIConnectionError | httpx.HTTPError):  # incl. timeouts
        return _Failure(provider, "unreachable or timed out", False)
    if isinstance(exc, openai.LengthFinishReasonError):
        return _Failure(provider, "reply too long", False)
    return _Failure(provider, "unusable answer", False)  # empty / invalid / refused output


def _unavailable(failures: Sequence[_Failure]) -> LlmUnavailableError:
    detail = "; ".join(f"{failure.provider}: {failure.reason}" for failure in failures)
    advice = (
        "Fix the account or key (see .env), then try again."
        if any(failure.needs_fixing for failure in failures)
        else "Try again in a moment."
    )
    return LlmUnavailableError(f"The language model is unavailable ({detail}). {advice}")


def _repair_request(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or 'root'}: {error['msg']}"
            for error in exc.errors()[:_REPAIR_ERRORS_SHOWN]
        )
        return f"Your previous reply was rejected ({problems}). Reply again with corrected JSON."
    return "Your previous reply was not the requested JSON. Reply with JSON matching the schema."


class ChatStream:
    """An answer being streamed. Iterate for text pieces; token usage is set once exhausted.
    Always close() it (it stops the provider's stream if the client went away)."""

    def __init__(self, route: Route, stream: Any) -> None:
        self.provider = route.provider
        self.model = route.model
        self.tokens_in: int | None = None
        self.tokens_out: int | None = None
        self._stream = stream
        self._chunks = iter(stream)
        self._first = ""

    def _next_text(self) -> str | None:
        """Next non-empty text piece, recording usage on the way; None at the end."""
        for chunk in self._chunks:
            usage = getattr(chunk, "usage", None)
            if usage is not None:
                self.tokens_in, self.tokens_out = usage.prompt_tokens, usage.completion_tokens
            if chunk.choices and (text := chunk.choices[0].delta.content):
                return text
        return None

    def wait_for_first_token(self) -> None:
        text = self._next_text()
        if text is None:
            raise _EmptyAnswerError
        self._first = text

    def __iter__(self) -> Iterator[str]:
        yield self._first
        try:
            while (text := self._next_text()) is not None:
                yield text
        except _PROVIDER_ERRORS as exc:
            log.exception("llm.stream_interrupted", provider=self.provider, model=self.model)
            raise LlmStreamInterruptedError from exc

    def close(self) -> None:
        close = getattr(self._stream, "close", None)
        if close is not None:
            close()


class LlmGateway:
    def __init__(self, settings: Settings) -> None:
        keys = {
            "openai": settings.openai_api_key,
            "groq": settings.groq_api_key,
            "openrouter": settings.openrouter_api_key,
            "gemini": settings.gemini_api_key,
        }
        self._clients = {
            provider: OpenAI(
                api_key=key.get_secret_value(),
                base_url=PROVIDER_BASE_URLS[provider],
                timeout=settings.llm_timeout_seconds,
                max_retries=SDK_MAX_RETRIES,
            )
            for provider, key in keys.items()
            if key.get_secret_value()
        }
        fallbacks = [
            Route(provider, model, effort)
            for provider, model, effort in (
                (
                    settings.fallback_provider,
                    settings.fallback_model,
                    settings.fallback_reasoning_effort,
                ),
                (
                    settings.second_fallback_provider,
                    settings.second_fallback_model,
                    settings.second_fallback_reasoning_effort,
                ),
            )
            if provider and model
        ]
        self.chat_routes = self._usable(
            Route(
                settings.default_chat_provider,
                settings.default_chat_model,
                settings.default_chat_reasoning_effort,
            ),
            *fallbacks,
        )
        builder = Route(
            settings.builder_provider,
            settings.builder_model,
            settings.builder_reasoning_effort,
            settings.builder_timeout_seconds,
        )
        # Reading documents: the (faster) map model with the normal timeout, so an overloaded
        # free model fails over in minutes, not after three long builder timeouts.
        reader = Route(
            settings.builder_provider,
            settings.builder_map_model or settings.builder_model,
            settings.builder_map_reasoning_effort,
        )
        self.reader_routes = self._usable(reader, *fallbacks)
        # Writing: the builder model, then the reading model (same provider, often less busy).
        self.builder_routes = self._usable(
            builder,
            replace(reader, timeout=builder.timeout),
            *(replace(route, timeout=builder.timeout) for route in fallbacks),
        )
        # Same model, lower effort and the normal timeout: an admin is waiting on these.
        self.interview_routes = self._usable(
            replace(
                builder,
                reasoning_effort=settings.interview_reasoning_effort,
                timeout=settings.llm_timeout_seconds,
            ),
            *fallbacks,
        )
        if not self.chat_routes and not self.builder_routes:
            log.warning(
                "llm.no_provider_configured",
                hint="set OPENAI_API_KEY, GROQ_API_KEY and/or OPENROUTER_API_KEY",
            )
        else:
            log.info(
                "llm.routes",
                chat=[f"{route.provider}:{route.model}" for route in self.chat_routes],
                builder=[f"{route.provider}:{route.model}" for route in self.builder_routes],
                reader=[f"{route.provider}:{route.model}" for route in self.reader_routes],
            )

    def json_routes(self, profile: JsonProfile) -> list[Route]:
        return {
            "builder": self.builder_routes,
            "reader": self.reader_routes,
            "interview": self.interview_routes,
        }[profile]

    def _usable(self, *candidates: Route) -> list[Route]:
        """The candidates whose provider has a key, in order, each provider+model once."""
        usable: list[Route] = []
        for route in candidates:
            seen = any((r.provider, r.model) == (route.provider, route.model) for r in usable)
            if route.provider in self._clients and not seen:
                usable.append(route)
        return usable

    def _open_stream(self, route: Route, messages: ChatMessages) -> Any:
        optional = request_options(route, structured=False)
        return self._clients[route.provider].chat.completions.create(
            model=route.model,
            messages=list(messages),
            stream=True,
            stream_options={"include_usage": True},
            max_completion_tokens=CHAT_MAX_OUTPUT_TOKENS,
            **optional,
        )

    def open_chat_stream(self, messages: ChatMessages) -> ChatStream:
        """Start streaming an answer, falling back across routes until one produces a token."""
        if not self.chat_routes:
            raise LlmUnavailableError(NO_PROVIDER_MESSAGE)
        failures: list[_Failure] = []
        for route in self.chat_routes:
            started = time.perf_counter()
            log.info("llm.request", provider=route.provider, model=route.model)
            stream: ChatStream | None = None
            try:
                stream = ChatStream(route, self._open_stream(route, messages))
                stream.wait_for_first_token()
            except (*_PROVIDER_ERRORS, _EmptyAnswerError) as exc:
                if stream is not None:
                    stream.close()
                failures.append(_failure(route.provider, exc))
                log.warning(
                    "llm.route_failed",
                    provider=route.provider,
                    model=route.model,
                    error_type=type(exc).__name__,
                    status_code=getattr(exc, "status_code", None),
                    error_code=getattr(exc, "code", None),
                    duration_ms=round((time.perf_counter() - started) * 1000),
                )
                continue
            log.info(
                "llm.first_token",
                provider=route.provider,
                model=route.model,
                ttft_ms=round((time.perf_counter() - started) * 1000),
            )
            return stream
        raise _unavailable(failures)

    # ---- structured output ------------------------------------------------------------------

    def _parse[T: BaseModel](self, route: Route, messages: ChatMessages, schema: type[T]) -> T:
        """One structured-output request. Raises ValidationError / _UnusableOutputError for
        bad output and provider errors (incl. a reply cut off at the token limit) otherwise."""
        optional = request_options(route, structured=True)
        client = self._clients[route.provider]
        if route.timeout is not None:
            client = client.with_options(timeout=route.timeout)
        completion = client.chat.completions.parse(
            model=route.model,
            messages=list(messages),
            response_format=schema,
            max_completion_tokens=JSON_MAX_OUTPUT_TOKENS,
            **optional,
        )
        if completion.usage is not None:
            log.info(
                "llm.usage",
                provider=route.provider,
                model=route.model,
                tokens_in=completion.usage.prompt_tokens,
                tokens_out=completion.usage.completion_tokens,
            )
        message = completion.choices[0].message
        if message.parsed is None:
            raise _UnusableOutputError("refused" if message.refusal else "no content")
        return message.parsed

    def generate_json[T: BaseModel](
        self,
        messages: ChatMessages,
        schema: type[T],
        *,
        task: str,
        profile: JsonProfile = "builder",
    ) -> T:
        """A reply validated against `schema`, from the profile's routes. `task` labels logs."""
        routes = self.json_routes(profile)
        if not routes:
            raise LlmUnavailableError(NO_PROVIDER_MESSAGE)
        failures: list[_Failure] = []
        for route in routes:
            attempt_messages = list(messages)
            last_error: Exception | None = None
            for attempt in range(1, JSON_REPAIR_RETRIES + 2):
                started = time.perf_counter()
                log.info(
                    "llm.json_request",
                    task=task,
                    provider=route.provider,
                    model=route.model,
                    attempt=attempt,
                )
                try:
                    result = self._parse(route, attempt_messages, schema)
                except (ValidationError, _UnusableOutputError) as exc:
                    last_error = exc
                    log.warning(
                        "llm.json_invalid",
                        task=task,
                        provider=route.provider,
                        model=route.model,
                        attempt=attempt,
                        error_type=type(exc).__name__,
                    )
                    attempt_messages = [
                        *messages,
                        {"role": "user", "content": _repair_request(exc)},
                    ]
                    continue
                except _PROVIDER_ERRORS as exc:
                    last_error = exc
                    log.warning(
                        "llm.route_failed",
                        task=task,
                        provider=route.provider,
                        model=route.model,
                        error_type=type(exc).__name__,
                        status_code=getattr(exc, "status_code", None),
                        error_code=getattr(exc, "code", None),
                        duration_ms=round((time.perf_counter() - started) * 1000),
                    )
                    break
                log.info(
                    "llm.json_ok",
                    task=task,
                    provider=route.provider,
                    model=route.model,
                    duration_ms=round((time.perf_counter() - started) * 1000),
                )
                return result
            if last_error is not None:
                failures.append(_failure(route.provider, last_error))
        raise _unavailable(failures)


@lru_cache
def get_llm_gateway() -> LlmGateway:
    return LlmGateway(get_settings())
