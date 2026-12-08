"""The only place the Streamlit UI talks to the backend. Never import from app/ here."""

import json
import logging
import time
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
from pydantic import SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("ui.api_client")

REQUEST_TIMEOUT_SECONDS = 30.0
UPLOAD_TIMEOUT_SECONDS = 120.0
PERSONA_PICKER_LIMIT = 100  # ponytail: personas beyond the first 100 aren't listed; page if needed
DOCUMENT_LIST_LIMIT = 100  # ponytail: same ceiling for documents per persona
CONVERSATION_LIST_LIMIT = 100  # ponytail: and for conversations
MESSAGE_LIST_LIMIT = 100  # newest messages shown per conversation
ISSUE_LIST_LIMIT = 100  # auto-draft reports at most 20
# Max silence between streamed events. Must outlast the backend's worst case before it sends
# an `error` event: 2 providers x 3 attempts x LLM_TIMEOUT_SECONDS (60) + backoff.
CHAT_READ_TIMEOUT_SECONDS = 420.0
# Interview calls wait on the model (questions, section rewrites) before answering; same
# worst case as chat.
INTERVIEW_TIMEOUT_SECONDS = CHAT_READ_TIMEOUT_SECONDS


class UiSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[1] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    api_base_url: str = "http://localhost:8000/api/v1"
    admin_api_key: SecretStr


class ApiError(Exception):
    """Any failed backend call, carrying the backend's standard error shape."""

    def __init__(
        self, status_code: int, code: str, message: str, details: list[Any] | None = None
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or []

    def describe(self) -> str:
        """Message plus per-field details, as markdown for st.error()."""
        lines = [self.message]
        for detail in self.details:
            if isinstance(detail, dict) and "field" in detail:
                lines.append(f"- `{detail['field']}`: {detail.get('message', 'invalid')}")
        return "\n".join(lines)


class ApiClient:
    def __init__(self, settings: UiSettings) -> None:
        self._base_url = settings.api_base_url
        self._http = httpx.Client(
            base_url=settings.api_base_url,
            headers={"X-API-Key": settings.admin_api_key.get_secret_value()},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        started = time.perf_counter()
        log.info("api.call method=%s path=%s", method, path)
        try:
            response = self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            log.error("api.unreachable method=%s path=%s error=%r", method, path, exc)
            raise ApiError(
                0,
                "BACKEND_UNREACHABLE",
                f"Can't reach the backend at {self._base_url}. Is it running?",
            ) from exc

        duration_ms = round((time.perf_counter() - started) * 1000)
        request_id = response.headers.get("X-Request-ID", "-")
        if response.is_error:
            error = _parse_error(response)
            log.error(
                "api.error method=%s path=%s status=%s code=%s request_id=%s duration_ms=%s",
                method,
                path,
                response.status_code,
                error.code,
                request_id,
                duration_ms,
            )
            raise error
        log.info(
            "api.response method=%s path=%s status=%s request_id=%s duration_ms=%s",
            method,
            path,
            response.status_code,
            request_id,
            duration_ms,
        )
        return None if response.status_code == 204 else response.json()

    # ---- health ---------------------------------------------------------------------------

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/health")

    def interview_enabled(self) -> bool:
        """INTERVIEW_ENABLED on the backend. Assumed on when health can't say (degraded)."""
        try:
            return bool(self.health().get("features", {}).get("interview", True))
        except ApiError as exc:
            if exc.code == "BACKEND_UNREACHABLE":
                raise
            return True

    # ---- personas -------------------------------------------------------------------------

    def list_personas(self, limit: int = PERSONA_PICKER_LIMIT, offset: int = 0) -> dict[str, Any]:
        return self._request("GET", "/personas", params={"limit": limit, "offset": offset})

    def get_persona(self, persona_id: str) -> dict[str, Any]:
        return self._request("GET", f"/personas/{persona_id}")

    def create_persona(self, name: str, description: str) -> dict[str, Any]:
        return self._request("POST", "/personas", json={"name": name, "description": description})

    def update_persona(self, persona_id: str, name: str, description: str) -> dict[str, Any]:
        return self._request(
            "PATCH", f"/personas/{persona_id}", json={"name": name, "description": description}
        )

    def delete_persona(self, persona_id: str) -> None:
        self._request("DELETE", f"/personas/{persona_id}")

    # ---- draft & versions -----------------------------------------------------------------

    def get_draft(self, persona_id: str) -> dict[str, Any]:
        return self._request("GET", f"/personas/{persona_id}/draft")

    def update_draft(self, persona_id: str, revision: int, **fields: Any) -> dict[str, Any]:
        return self._request(
            "PATCH", f"/personas/{persona_id}/draft", json={"revision": revision, **fields}
        )

    def publish(self, persona_id: str) -> dict[str, Any]:
        return self._request("POST", f"/personas/{persona_id}/publish")

    def list_versions(self, persona_id: str, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        return self._request(
            "GET", f"/personas/{persona_id}/versions", params={"limit": limit, "offset": offset}
        )

    def rollback(self, persona_id: str, version_id: str) -> dict[str, Any]:
        return self._request("POST", f"/personas/{persona_id}/versions/{version_id}/rollback")

    # ---- auto-draft -----------------------------------------------------------------------

    def generate_draft(self, persona_id: str, overwrite: bool) -> dict[str, Any]:
        """Starts the job; poll get_persona() until draft_status leaves 'running'."""
        return self._request(
            "POST",
            f"/personas/{persona_id}/draft/generate",
            params={"overwrite": overwrite},
        )

    def list_issues(
        self,
        persona_id: str,
        status: str | None = None,
        limit: int = ISSUE_LIST_LIMIT,
        offset: int = 0,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if status is not None:
            params["status"] = status
        return self._request("GET", f"/personas/{persona_id}/issues", params=params)

    # ---- interview ------------------------------------------------------------------------

    def interview_next(self, persona_id: str) -> dict[str, Any]:
        return self._request(
            "GET", f"/personas/{persona_id}/interview/next", timeout=INTERVIEW_TIMEOUT_SECONDS
        )

    def submit_interview(
        self, persona_id: str, answers: list[dict[str, Any]], skip_issue_ids: list[str]
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/personas/{persona_id}/interview/answers",
            json={"answers": answers, "skip_issue_ids": skip_issue_ids},
            timeout=INTERVIEW_TIMEOUT_SECONDS,
        )

    # ---- documents ------------------------------------------------------------------------

    def list_documents(
        self, persona_id: str, limit: int = DOCUMENT_LIST_LIMIT, offset: int = 0
    ) -> dict[str, Any]:
        return self._request(
            "GET", f"/personas/{persona_id}/documents", params={"limit": limit, "offset": offset}
        )

    def upload_document(self, persona_id: str, filename: str, data: bytes) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/personas/{persona_id}/documents",
            files={"file": (filename, data)},
            timeout=UPLOAD_TIMEOUT_SECONDS,
        )

    def delete_document(self, persona_id: str, document_id: str) -> None:
        self._request("DELETE", f"/personas/{persona_id}/documents/{document_id}")

    # ---- chat -----------------------------------------------------------------------------

    def list_conversations(
        self, persona_id: str, limit: int = CONVERSATION_LIST_LIMIT, offset: int = 0
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/personas/{persona_id}/conversations",
            params={"limit": limit, "offset": offset},
        )

    def list_messages(
        self, conversation_id: str, limit: int = MESSAGE_LIST_LIMIT, offset: int = 0
    ) -> dict[str, Any]:
        """Newest first."""
        return self._request(
            "GET",
            f"/conversations/{conversation_id}/messages",
            params={"limit": limit, "offset": offset},
        )

    def delete_conversation(self, conversation_id: str) -> None:
        self._request("DELETE", f"/conversations/{conversation_id}")

    def stream_chat(
        self, persona_id: str, message: str, conversation_id: str | None
    ) -> Iterator[dict[str, Any]]:
        """Yields the backend's Server-Sent Events as {"event": name, "data": {...}}."""
        path = f"/personas/{persona_id}/chat"
        log.info("api.call method=POST path=%s stream=true", path)
        try:
            with self._http.stream(
                "POST",
                path,
                json={"message": message, "conversation_id": conversation_id},
                timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS, read=CHAT_READ_TIMEOUT_SECONDS),
            ) as response:
                request_id = response.headers.get("X-Request-ID", "-")
                if response.is_error:
                    response.read()
                    error = _parse_error(response)
                    log.error(
                        "api.error path=%s status=%s code=%s request_id=%s",
                        path,
                        response.status_code,
                        error.code,
                        request_id,
                    )
                    raise error
                event = ""
                for line in response.iter_lines():
                    if line.startswith("event: "):
                        event = line.removeprefix("event: ")
                    elif line.startswith("data: ") and event:
                        data = json.loads(line.removeprefix("data: "))
                        if event in ("done", "error"):
                            log.info(
                                "api.stream_%s path=%s request_id=%s detail=%s",
                                event,
                                path,
                                request_id,
                                data.get("code") or data.get("provider"),
                            )
                        yield {"event": event, "data": data}
        except httpx.HTTPError as exc:
            log.error("api.unreachable method=POST path=%s error=%r", path, exc)
            raise ApiError(
                0, "BACKEND_UNREACHABLE", f"Lost the connection to the backend at {self._base_url}."
            ) from exc


def _parse_error(response: httpx.Response) -> ApiError:
    try:
        error = response.json()["error"]
        return ApiError(response.status_code, error["code"], error["message"], error["details"])
    except (ValueError, KeyError, TypeError):
        return ApiError(
            response.status_code, "HTTP_ERROR", f"Backend error {response.status_code}."
        )


@lru_cache
def get_client() -> ApiClient:
    try:
        settings = UiSettings()
    except ValidationError as exc:
        raise ApiError(
            0, "CONFIG_ERROR", "ADMIN_API_KEY is missing from .env (see .env.example)."
        ) from exc
    return ApiClient(settings)
