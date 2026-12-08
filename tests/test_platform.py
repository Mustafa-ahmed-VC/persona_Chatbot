"""Phase 0: health check, request IDs, and the single error-response shape."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.core.errors import AppError


class _TeapotError(AppError):
    status_code = 418
    code = "TEAPOT"


class _Payload(BaseModel):
    name: str


@pytest.fixture
def client_with_probe_routes(app: FastAPI) -> TestClient:
    @app.get("/probe/app-error")
    def raise_app_error() -> None:
        raise _TeapotError("short and stout", details=[{"hint": "tip me over"}])

    @app.get("/probe/crash")
    def crash() -> None:
        raise RuntimeError("secret internal detail")

    @app.post("/probe/validate")
    def validate(payload: _Payload) -> _Payload:
        return payload

    return TestClient(app)


def _assert_error_shape(body: dict, code: str) -> None:
    assert body["success"] is False
    assert body["error"]["code"] == code
    assert isinstance(body["error"]["message"], str)
    assert isinstance(body["error"]["details"], list)


def test_health_ok(client: TestClient) -> None:
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["checks"] == {"database": "ok", "vector_store": "ok"}
    assert body["features"] == {"interview": True}
    assert body["environment"] == "test"
    assert response.headers["X-Request-ID"]


def test_incoming_request_id_is_echoed_and_bad_ones_replaced(client: TestClient) -> None:
    echoed = client.get("/api/v1/health", headers={"X-Request-ID": "trace-123"})
    assert echoed.headers["X-Request-ID"] == "trace-123"

    replaced = client.get("/api/v1/health", headers={"X-Request-ID": "bad id <script>"})
    assert replaced.headers["X-Request-ID"] != "bad id <script>"
    assert len(replaced.headers["X-Request-ID"]) == 32


def test_unknown_route_uses_error_shape(client: TestClient) -> None:
    response = client.get("/api/v1/does-not-exist")

    assert response.status_code == 404
    _assert_error_shape(response.json(), "NOT_FOUND")


def test_app_error_uses_its_status_code_and_details(client_with_probe_routes: TestClient) -> None:
    response = client_with_probe_routes.get("/probe/app-error")

    assert response.status_code == 418
    body = response.json()
    _assert_error_shape(body, "TEAPOT")
    assert body["error"]["details"] == [{"hint": "tip me over"}]


def test_validation_error_lists_fields(client_with_probe_routes: TestClient) -> None:
    response = client_with_probe_routes.post("/probe/validate", json={})

    assert response.status_code == 422
    body = response.json()
    _assert_error_shape(body, "VALIDATION_ERROR")
    assert body["error"]["details"][0]["field"] == "body.name"


def test_unhandled_error_is_500_without_leaking_internals(
    client_with_probe_routes: TestClient,
) -> None:
    response = client_with_probe_routes.get("/probe/crash")

    assert response.status_code == 500
    _assert_error_shape(response.json(), "INTERNAL_ERROR")
    assert "secret internal detail" not in response.text
    assert response.headers["X-Request-ID"]
