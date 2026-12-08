"""Local CPU embeddings with fastembed. The model is downloaded and loaded on first use."""

import threading
import time
from collections.abc import Sequence
from functools import lru_cache
from typing import Any

import structlog
from fastembed import TextEmbedding

from app.core.config import get_settings

log = structlog.get_logger(__name__)

EMBED_BATCH_SIZE = 32


class EmbeddingError(Exception):
    """The embedding model couldn't be loaded or run. Message is user-facing."""


def model_dimension(model_name: str) -> int:
    """Vector size of a fastembed model, from its static catalogue (no download)."""
    for model in TextEmbedding.list_supported_models():
        if model["model"].lower() == model_name.lower():
            return int(model["dim"])
    raise ValueError(
        f"EMBEDDING_MODEL {model_name!r} is not supported by fastembed. "
        "See TextEmbedding.list_supported_models()."
    )


class Embedder:
    def __init__(self, model_name: str, cache_dir: str) -> None:
        self.model_name = model_name
        self.dim = model_dimension(model_name)
        self._cache_dir = cache_dir
        self._model: Any = None
        # ponytail: one embedding job at a time; onnxruntime already uses every core, so
        # parallel uploads would only thrash. Move to a worker queue when multi-user.
        self._lock = threading.Lock()

    def _load_model(self) -> Any:
        log.info("embedder.loading", model=self.model_name)
        started = time.perf_counter()
        model = TextEmbedding(model_name=self.model_name, cache_dir=self._cache_dir)
        log.info(
            "embedder.loaded",
            model=self.model_name,
            duration_ms=round((time.perf_counter() - started) * 1000),
        )
        return model

    def _ensure_model(self) -> Any:
        """Call with the lock held."""
        if self._model is None:
            try:
                self._model = self._load_model()
            except Exception as exc:
                # Download/IO/onnx failures come in many types; all mean "model unavailable".
                log.exception("embedder.load_failed", model=self.model_name)
                raise EmbeddingError(
                    f"Could not load embedding model {self.model_name} "
                    "(first use downloads it; check the internet connection)."
                ) from exc
        return self._model

    def embed_query(self, text: str) -> list[float]:
        with self._lock:
            model = self._ensure_model()
            return next(iter(model.query_embed(text))).tolist()

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        with self._lock:
            self._ensure_model()
            started = time.perf_counter()
            vectors = [
                vector.tolist()
                for vector in self._model.passage_embed(list(texts), batch_size=EMBED_BATCH_SIZE)
            ]
        log.debug(
            "embedder.embedded",
            count=len(vectors),
            duration_ms=round((time.perf_counter() - started) * 1000),
        )
        if len(vectors) != len(texts):
            raise EmbeddingError("Embedding model returned the wrong number of vectors.")
        return vectors


@lru_cache
def get_embedder() -> Embedder:
    settings = get_settings()
    return Embedder(settings.embedding_model, str(settings.models_dir))
