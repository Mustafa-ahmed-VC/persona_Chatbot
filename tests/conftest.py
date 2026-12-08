import hashlib
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlmodel import Session, col

from app.core.config import Settings, get_settings
from app.db.models import Persona, utcnow
from app.db.session import alembic_config, get_engine
from app.llm.gateway import get_llm_gateway
from app.rag.embedder import Embedder, get_embedder
from app.rag.vector_store import get_vector_store

TEST_API_KEY = "test-admin-key-0123456789"


class FakeEmbeddingModel:
    """Deterministic stand-in for fastembed: same text, same vector; no model download."""

    def __init__(self, dim: int) -> None:
        self.dim = dim

    def _vector(self, text: str) -> np.ndarray:
        seed = int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big")
        return np.random.default_rng(seed).random(self.dim, dtype=np.float32)

    def passage_embed(self, texts: list[str], batch_size: int) -> Iterator[np.ndarray]:
        return map(self._vector, texts)

    def query_embed(self, query: str) -> Iterator[np.ndarray]:
        return iter([self._vector(query)])


def mark_drafted(persona_id: str) -> None:
    """Unlock manual draft editing without running an auto-draft (tests that edit by hand)."""
    with Session(get_engine()) as session:
        session.execute(
            update(Persona).where(col(Persona.id) == persona_id).values(drafted_at=utcnow())
        )
        session.commit()


def _reset_caches() -> None:
    if get_vector_store.cache_info().currsize:
        get_vector_store().close()
    for cached in (get_settings, get_engine, get_embedder, get_vector_store, get_llm_gateway):
        cached.cache_clear()


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    """A fresh app per test, with its own throwaway DATA_DIR (SQLite, embedded Qdrant,
    uploads), migrated with the real Alembic migrations so they are exercised by every test."""
    # Hermetic: the developer's .env (models, providers, keys) must not change test behaviour.
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("ADMIN_API_KEY", TEST_API_KEY)
    monkeypatch.setenv("QDRANT_URL", "")
    # Dummy keys so both chat routes exist; tests fake the provider call (no network).
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    monkeypatch.setenv("DEFAULT_CHAT_PROVIDER", "openai")
    monkeypatch.setenv("FALLBACK_PROVIDER", "groq")
    monkeypatch.setattr(Embedder, "_load_model", lambda self: FakeEmbeddingModel(self.dim))
    _reset_caches()
    command.upgrade(alembic_config(), "head")

    # Imported here: importing app.main builds the module-level app, which needs the env above.
    from app.main import create_app

    yield create_app()
    if get_engine.cache_info().currsize:
        get_engine().dispose()
    _reset_caches()


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, headers={"X-API-Key": TEST_API_KEY}) as test_client:
        yield test_client
