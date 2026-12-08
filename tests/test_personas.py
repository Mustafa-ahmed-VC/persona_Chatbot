"""Phase 1: API key, personas CRUD, draft editing, publish / version history / rollback."""

from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from conftest import mark_drafted
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import SQLModel

from app.db.session import get_engine

API = "/api/v1"


def _create(client: TestClient, name: str = "Me — Analyst") -> dict[str, Any]:
    response = client.post(f"{API}/personas", json={"name": name, "description": "essays"})
    assert response.status_code == 201, response.text
    mark_drafted(response.json()["id"])
    return response.json()


def _edit_draft(client: TestClient, persona_id: str, **changes: Any) -> dict[str, Any]:
    draft = client.get(f"{API}/personas/{persona_id}/draft").json()
    response = client.patch(
        f"{API}/personas/{persona_id}/draft", json={"revision": draft["revision"], **changes}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _publish(client: TestClient, persona_id: str) -> dict[str, Any]:
    response = client.post(f"{API}/personas/{persona_id}/publish")
    assert response.status_code == 200, response.text
    return response.json()


# SQLite can't reflect the lower(name) expression index; uniqueness is covered by its own test.
@pytest.mark.filterwarnings("ignore:.*expression-based index")
def test_migrations_match_models(client: TestClient) -> None:
    """Fails when a model changes without a matching Alembic migration."""
    with get_engine().connect() as connection:
        diff = compare_metadata(MigrationContext.configure(connection), SQLModel.metadata)
    assert diff == []


def test_api_key_is_required_except_for_health(app: FastAPI) -> None:
    with TestClient(app) as anonymous:
        assert anonymous.get(f"{API}/health").status_code == 200

        missing = anonymous.get(f"{API}/personas")
        assert missing.status_code == 401
        assert missing.json()["error"]["code"] == "UNAUTHORIZED"

        wrong = anonymous.get(f"{API}/personas", headers={"X-API-Key": "wrong-key-0123456789"})
        assert wrong.status_code == 401


def test_create_persona_starts_with_empty_draft_and_nothing_live(client: TestClient) -> None:
    persona = _create(client)

    assert persona["name"] == "Me — Analyst"
    assert persona["active_version_id"] is None
    draft = client.get(f"{API}/personas/{persona['id']}/draft").json()
    assert draft["status"] == "draft"
    assert draft["version_no"] is None
    assert draft["soul_md"] == ""
    assert draft["revision"] == 1
    assert draft["traits"]["formality"] == 3


def test_persona_names_are_unique_case_insensitive(client: TestClient) -> None:
    first = _create(client, "Ada")
    _create(client, "Grace")

    assert client.post(f"{API}/personas", json={"name": "  ADA "}).status_code == 409
    rename = client.patch(f"{API}/personas/{first['id']}", json={"name": "grace"})
    assert rename.status_code == 409
    assert client.patch(f"{API}/personas/{first['id']}", json={"name": "ada"}).status_code == 200
    assert client.post(f"{API}/personas", json={"name": "   "}).status_code == 422


def test_list_personas_is_paginated_and_shows_live_version(client: TestClient) -> None:
    for name in ("Charlie", "alice", "Bob"):
        _create(client, name)
    bob = client.get(f"{API}/personas", params={"limit": 1, "offset": 1}).json()

    assert bob["total"] == 3
    assert [item["name"] for item in bob["items"]] == ["Bob"]
    assert client.get(f"{API}/personas", params={"limit": 101}).status_code == 422

    _edit_draft(client, bob["items"][0]["id"], soul_md="# Soul", style_md="# Style")
    _publish(client, bob["items"][0]["id"])
    listed = client.get(f"{API}/personas").json()["items"]
    assert [item["active_version_no"] for item in listed] == [None, 1, None]


def test_publish_rollback_lifecycle(client: TestClient) -> None:
    persona_id = _create(client)["id"]

    _edit_draft(client, persona_id, soul_md="v1 soul", style_md="v1 style", note="first")
    v1 = _publish(client, persona_id)
    assert (v1["version_no"], v1["status"], v1["note"]) == (1, "published", "first")

    # Publishing clones the live version into a fresh draft.
    draft = client.get(f"{API}/personas/{persona_id}/draft").json()
    assert (draft["soul_md"], draft["revision"], draft["note"]) == ("v1 soul", 1, "")

    traits = {**draft["traits"], "directness": 5}
    _edit_draft(client, persona_id, soul_md="v2 soul", traits=traits)
    v2 = _publish(client, persona_id)
    assert v2["version_no"] == 2
    assert v2["traits"]["directness"] == 5
    _edit_draft(client, persona_id, soul_md="unpublished work")

    rolled = client.post(f"{API}/personas/{persona_id}/versions/{v1['id']}/rollback")
    assert rolled.status_code == 200
    assert (rolled.json()["version_no"], rolled.json()["status"]) == (1, "published")

    persona = client.get(f"{API}/personas/{persona_id}").json()
    assert persona["active_version_id"] == v1["id"]
    history = client.get(f"{API}/personas/{persona_id}/versions").json()
    assert [(v["version_no"], v["status"]) for v in history["items"]] == [
        (2, "archived"),
        (1, "published"),
    ]
    # Rollback leaves the draft alone.
    assert client.get(f"{API}/personas/{persona_id}/draft").json()["soul_md"] == "unpublished work"

    # Publishing again after a rollback continues the numbering.
    assert _publish(client, persona_id)["version_no"] == 3


def test_publish_requires_soul_and_style(client: TestClient) -> None:
    persona_id = _create(client)["id"]
    _edit_draft(client, persona_id, soul_md="has soul", style_md="   ")

    response = client.post(f"{API}/personas/{persona_id}/publish")

    assert response.status_code == 409
    assert [d["field"] for d in response.json()["error"]["details"]] == ["style_md"]


def test_stale_draft_revision_is_rejected(client: TestClient) -> None:
    persona_id = _create(client)["id"]
    url = f"{API}/personas/{persona_id}/draft"

    assert client.patch(url, json={"revision": 1, "soul_md": "tab A"}).status_code == 200
    stale = client.patch(url, json={"revision": 1, "soul_md": "tab B"})

    assert stale.status_code == 409
    assert stale.json()["error"]["details"][0]["current_revision"] == 2
    assert client.get(url).json()["soul_md"] == "tab A"


def test_draft_rejects_partial_traits_and_unknown_fields(client: TestClient) -> None:
    persona_id = _create(client)["id"]
    url = f"{API}/personas/{persona_id}/draft"

    assert client.patch(url, json={"revision": 1, "traits": {"humor": 5}}).status_code == 422
    assert client.patch(url, json={"revision": 1, "status": "published"}).status_code == 422


def test_rollback_guards(client: TestClient) -> None:
    persona_id = _create(client)["id"]
    other_id = _create(client, "Other")["id"]
    _edit_draft(client, persona_id, soul_md="s", style_md="s")
    live = _publish(client, persona_id)
    draft = client.get(f"{API}/personas/{persona_id}/draft").json()

    def rollback(pid: str, vid: str) -> int:
        return client.post(f"{API}/personas/{pid}/versions/{vid}/rollback").status_code

    assert rollback(persona_id, live["id"]) == 409  # already live
    assert rollback(persona_id, draft["id"]) == 409  # draft
    assert rollback(other_id, live["id"]) == 404  # another persona's version
    assert rollback(persona_id, "missing") == 404


def test_delete_persona_cascades_versions(client: TestClient) -> None:
    persona_id = _create(client)["id"]
    _edit_draft(client, persona_id, soul_md="s", style_md="s")
    _publish(client, persona_id)

    assert client.delete(f"{API}/personas/{persona_id}").status_code == 204
    assert client.get(f"{API}/personas/{persona_id}").status_code == 404
    assert client.get(f"{API}/personas/{persona_id}/draft").status_code == 404
    with get_engine().connect() as connection:
        remaining = connection.execute(text("SELECT COUNT(*) FROM persona_versions")).scalar()
    assert remaining == 0
