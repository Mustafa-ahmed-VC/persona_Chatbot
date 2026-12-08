"""Phase 3: streaming chat (SSE), provider fallback, history, retries, conversations."""

import json
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest
from conftest import mark_drafted
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.errors import VectorStoreUnavailableError
from app.llm.gateway import LlmGateway, Route, get_llm_gateway, request_options
from app.rag.vector_store import VectorStore

API = "/api/v1"
SOUL = "I believe markets are conversations and prices are arguments."

Behaviour = Callable[[], Iterator[Any]]


def _chunk(text: str) -> Any:
    return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))])


def _usage(tokens_in: int, tokens_out: int) -> Any:
    return SimpleNamespace(
        choices=[], usage=SimpleNamespace(prompt_tokens=tokens_in, completion_tokens=tokens_out)
    )


def _connection_error() -> openai.APIConnectionError:
    return openai.APIConnectionError(request=httpx.Request("POST", "https://llm.test"))


def answer(*pieces: str) -> Behaviour:
    def stream() -> Iterator[Any]:
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=None))])
        yield from map(_chunk, pieces)
        yield _usage(120, 7)

    return stream


def fails() -> Behaviour:
    def stream() -> Iterator[Any]:
        raise _connection_error()

    return stream


def breaks_after(text: str) -> Behaviour:
    def stream() -> Iterator[Any]:
        yield _chunk(text)
        raise _connection_error()

    return stream


class FakeLlm:
    """Replaces the provider call. `script` maps provider -> behaviour; records every call."""

    def __init__(self) -> None:
        self.script: dict[str, Behaviour] = {}
        self.calls: list[tuple[str, list[dict[str, str]]]] = []

    def open(self, route: Route, messages: Any) -> Iterator[Any]:
        # Set on the class as an already-bound method, so it isn't re-bound to the gateway.
        self.calls.append((route.provider, list(messages)))
        return self.script.get(route.provider, answer("Hello", " there."))()

    @property
    def last_system_prompt(self) -> str:
        return self.calls[-1][1][0]["content"]


@pytest.fixture
def llm(monkeypatch: pytest.MonkeyPatch) -> FakeLlm:
    fake = FakeLlm()
    monkeypatch.setattr(LlmGateway, "_open_stream", fake.open)
    return fake


def _events(response: httpx.Response) -> list[tuple[str, dict[str, Any]]]:
    assert response.headers["content-type"].startswith("text/event-stream")
    events = []
    for block in response.text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((lines["event"], json.loads(lines["data"])))
    return events


def _published_persona(client: TestClient, name: str = "Analyst", **traits: int) -> str:
    persona_id = client.post(f"{API}/personas", json={"name": name}).json()["id"]
    mark_drafted(persona_id)
    draft = client.get(f"{API}/personas/{persona_id}/draft").json()
    edit = client.patch(
        f"{API}/personas/{persona_id}/draft",
        json={
            "revision": draft["revision"],
            "soul_md": SOUL,
            "style_md": "Short sentences.",
            "traits": {**draft["traits"], **traits},
        },
    )
    assert edit.status_code == 200, edit.text
    assert client.post(f"{API}/personas/{persona_id}/publish").status_code == 200
    return persona_id


def _chat(
    client: TestClient, persona_id: str, message: str, conversation_id: str | None = None
) -> list[tuple[str, dict[str, Any]]]:
    response = client.post(
        f"{API}/personas/{persona_id}/chat",
        json={"message": message, "conversation_id": conversation_id},
    )
    assert response.status_code == 200, response.text
    return _events(response)


def _messages(client: TestClient, conversation_id: str) -> list[dict[str, Any]]:
    response = client.get(f"{API}/conversations/{conversation_id}/messages")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def test_chat_streams_answer_and_saves_both_messages(client: TestClient, llm: FakeLlm) -> None:
    persona_id = _published_persona(client, directness=5)
    client.post(
        f"{API}/personas/{persona_id}/documents",
        files={"file": ("essay.txt", b"Prices are arguments people make with money.")},
    )

    events = _chat(client, persona_id, "What is a price?")

    names = [name for name, _ in events]
    assert names == ["start", "token", "token", "done"]
    conversation_id = events[0][1]["conversation_id"]
    assert "".join(data["text"] for name, data in events if name == "token") == "Hello there."
    done = events[-1][1]
    assert (done["provider"], done["tokens_in"], done["tokens_out"]) == ("openai", 120, 7)
    assert [source["filename"] for source in done["sources"]] == ["essay.txt"]

    system = llm.last_system_prompt
    assert SOUL in system
    assert "Be blunt." in system  # directness 5
    assert '<excerpt source="essay.txt">' in system and "Prices are arguments" in system

    newest, oldest = _messages(client, conversation_id)
    assert (oldest["role"], oldest["content"]) == ("user", "What is a price?")
    assert (newest["role"], newest["content"]) == ("assistant", "Hello there.")
    assert newest["id"] == done["message_id"]
    assert newest["sources"] == done["sources"]
    conversations = client.get(f"{API}/personas/{persona_id}/conversations").json()["items"]
    assert [c["title"] for c in conversations] == ["What is a price?"]


def test_follow_up_sends_history_in_order(client: TestClient, llm: FakeLlm) -> None:
    persona_id = _published_persona(client)
    conversation_id = _chat(client, persona_id, "First question")[0][1]["conversation_id"]

    _chat(client, persona_id, "Second question", conversation_id)

    _, messages = llm.calls[-1]
    assert [(m["role"], m["content"]) for m in messages[1:]] == [
        ("user", "First question"),
        ("assistant", "Hello there."),
        ("user", "Second question"),
    ]
    assert len(_messages(client, conversation_id)) == 4


def test_falls_back_to_second_provider_before_first_token(client: TestClient, llm: FakeLlm) -> None:
    persona_id = _published_persona(client)
    llm.script["openai"] = fails()

    events = _chat(client, persona_id, "Hi")

    assert [provider for provider, _ in llm.calls] == ["openai", "groq"]
    assert events[-1][0] == "done"
    assert events[-1][1]["provider"] == "groq"


def test_all_providers_down_keeps_question_and_retry_reuses_it(
    client: TestClient, llm: FakeLlm
) -> None:
    persona_id = _published_persona(client)
    llm.script = {"openai": fails(), "groq": fails()}

    events = _chat(client, persona_id, "Are you there?")

    assert events[-1] == (
        "error",
        {
            "code": "LLM_UNAVAILABLE",
            "message": "The language model is unavailable (openai: unreachable or timed out; "
            "groq: unreachable or timed out). Try again in a moment.",
        },
    )
    conversation_id = events[0][1]["conversation_id"]
    assert [m["role"] for m in _messages(client, conversation_id)] == ["user"]

    llm.script = {}
    retried = _chat(client, persona_id, "Are you there?", conversation_id)

    assert retried[-1][0] == "done"
    assert retried[0][1]["user_message_id"] == events[0][1]["user_message_id"]
    assert [m["role"] for m in _messages(client, conversation_id)] == ["assistant", "user"]


def _status_error(cls: type[openai.APIStatusError], status: int, **body: str) -> Behaviour:
    response = httpx.Response(
        status, request=httpx.Request("POST", "https://llm.test"), json={"error": body}
    )

    def stream() -> Iterator[Any]:
        raise cls(body.get("message", "error"), response=response, body=body)

    return stream


def test_second_fallback_openrouter_answers_when_both_others_fail(
    client: TestClient, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-openrouter-key")
    monkeypatch.setenv("SECOND_FALLBACK_PROVIDER", "openrouter")
    monkeypatch.setenv("SECOND_FALLBACK_MODEL", "nvidia/nemotron-3.5-super-vl:free")
    get_settings.cache_clear()
    get_llm_gateway.cache_clear()
    persona_id = _published_persona(client)
    llm.script = {"openai": fails(), "groq": fails()}

    events = _chat(client, persona_id, "Hi")

    assert [provider for provider, _ in llm.calls] == ["openai", "groq", "openrouter"]
    assert (events[-1][0], events[-1][1]["provider"]) == ("done", "openrouter")
    assert get_llm_gateway().builder_routes[-1].model == "nvidia/nemotron-3.5-super-vl:free"


def test_request_options_per_provider() -> None:
    openrouter = Route("openrouter", "some/model:free", "medium")

    assert request_options(Route("openai", "gpt-5-mini", "low"), structured=True) == {
        "reasoning_effort": "low"
    }
    assert request_options(Route("openai", "gpt-4.1-mini", ""), structured=False) == {}
    assert request_options(openrouter, structured=True) == {
        "extra_body": {
            "reasoning": {"effort": "medium"},
            "provider": {"require_parameters": True},
        }
    }
    assert request_options(openrouter, structured=False) == {
        "extra_body": {"reasoning": {"effort": "medium"}}
    }


def test_error_names_each_providers_problem(client: TestClient, llm: FakeLlm) -> None:
    persona_id = _published_persona(client)
    llm.script = {
        "openai": _status_error(
            openai.RateLimitError, 429, type="insufficient_quota", code="credit_balance_exhausted"
        ),
        "groq": _status_error(
            openai.RateLimitError, 429, type="tokens", code="rate_limit_exceeded"
        ),
    }

    message = _chat(client, persona_id, "Hi")[-1][1]["message"]

    assert message == (
        "The language model is unavailable (openai: no credit left on the account; "
        "groq: rate limit reached). Fix the account or key (see .env), then try again."
    )


def test_failure_mid_answer_discards_the_partial_answer(client: TestClient, llm: FakeLlm) -> None:
    persona_id = _published_persona(client)
    llm.script["openai"] = breaks_after("Half an ans")

    events = _chat(client, persona_id, "Tell me everything")

    assert [name for name, _ in events] == ["start", "token", "error"]
    assert events[-1][1]["code"] == "LLM_INTERRUPTED"
    assert [provider for provider, _ in llm.calls] == ["openai"]  # no fallback mid-answer
    conversation_id = events[0][1]["conversation_id"]
    assert [m["role"] for m in _messages(client, conversation_id)] == ["user"]


def test_empty_answer_counts_as_failure(client: TestClient, llm: FakeLlm) -> None:
    persona_id = _published_persona(client)
    llm.script["openai"] = answer()

    events = _chat(client, persona_id, "Hi")

    assert events[-1][1]["provider"] == "groq"


def test_chat_works_without_documents_or_vector_store(
    client: TestClient, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    persona_id = _published_persona(client)
    client.post(
        f"{API}/personas/{persona_id}/documents", files={"file": ("essay.txt", b"Some text.")}
    )

    def down(*_: Any, **__: Any) -> None:
        raise VectorStoreUnavailableError("down")

    monkeypatch.setattr(VectorStore, "search", down)
    events = _chat(client, persona_id, "Hi")

    assert events[-1][0] == "done"
    assert events[-1][1]["sources"] == []
    assert "<excerpt" not in llm.last_system_prompt


def test_chat_requires_published_persona_and_valid_input(client: TestClient, llm: FakeLlm) -> None:
    draft_only = client.post(f"{API}/personas", json={"name": "Draft"}).json()["id"]
    persona_id = _published_persona(client)
    other_id = _published_persona(client, "Other")
    other_conversation = _chat(client, other_id, "Hi")[0][1]["conversation_id"]

    def post(pid: str, body: dict[str, Any]) -> httpx.Response:
        return client.post(f"{API}/personas/{pid}/chat", json=body)

    unpublished = post(draft_only, {"message": "Hi"})
    assert unpublished.status_code == 409
    assert unpublished.json()["error"]["code"] == "PERSONA_NOT_PUBLISHED"
    assert post("missing", {"message": "Hi"}).status_code == 404
    assert post(persona_id, {"message": "   "}).status_code == 422
    assert post(persona_id, {"message": "x" * 8001}).status_code == 422
    foreign = post(persona_id, {"message": "Hi", "conversation_id": other_conversation})
    assert foreign.status_code == 404
    assert len(llm.calls) == 1  # only the setup chat reached the model


def test_delete_conversation_and_persona_cascade(client: TestClient, llm: FakeLlm) -> None:
    persona_id = _published_persona(client)
    first = _chat(client, persona_id, "One")[0][1]["conversation_id"]
    second = _chat(client, persona_id, "Two")[0][1]["conversation_id"]

    assert client.delete(f"{API}/conversations/{first}").status_code == 204
    assert client.get(f"{API}/conversations/{first}/messages").status_code == 404
    assert client.delete(f"{API}/conversations/{first}").status_code == 404

    assert client.delete(f"{API}/personas/{persona_id}").status_code == 204
    assert client.get(f"{API}/conversations/{second}/messages").status_code == 404
