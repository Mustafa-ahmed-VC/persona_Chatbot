"""Qdrant access for document chunks. Embedded on-disk mode when QDRANT_URL is empty, server
mode otherwise; the code paths are identical."""

import contextlib
import threading
import time
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import lru_cache

import structlog
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from app.core.config import Settings, get_settings
from app.core.errors import VectorStoreUnavailableError
from app.rag.embedder import get_embedder

log = structlog.get_logger(__name__)

UPSERT_BATCH_SIZE = 128
# Fixed namespace: point ID = uuid5(namespace, "doc:chunk"), so re-ingesting overwrites.
_POINT_NAMESPACE = uuid.UUID("5b0c9a52-3f4e-4c1d-9a57-1f2e8d6c4b30")
_KEYWORD_FIELDS = ("persona_id", "document_id")
_QDRANT_ERRORS = (ResponseHandlingException, UnexpectedResponse, ConnectionError, TimeoutError)


@dataclass(frozen=True)
class ChunkHit:
    document_id: str
    filename: str
    chunk_index: int
    text: str
    score: float


def point_id(document_id: str, chunk_index: int) -> str:
    return str(uuid.uuid5(_POINT_NAMESPACE, f"{document_id}:{chunk_index}"))


def _match(field: str, value: str) -> models.Filter:
    return models.Filter(
        must=[models.FieldCondition(key=field, match=models.MatchValue(value=value))]
    )


class VectorStore:
    def __init__(self, settings: Settings, dim: int) -> None:
        self.collection = settings.qdrant_collection
        self.dim = dim
        self.embedded = not settings.qdrant_url
        if self.embedded:
            settings.qdrant_path.mkdir(parents=True, exist_ok=True)
            # Raises RuntimeError if another process holds the folder lock.
            self.client = QdrantClient(path=str(settings.qdrant_path))
        else:
            self.client = QdrantClient(
                url=settings.qdrant_url,
                api_key=settings.qdrant_api_key.get_secret_value() or None,
            )
        # ponytail: embedded Qdrant isn't built for concurrent callers, so serialise calls
        # in that mode; server mode handles concurrency itself.
        self._lock: contextlib.AbstractContextManager[object] = (
            threading.Lock() if self.embedded else contextlib.nullcontext()
        )
        self._collection_ready = False
        log.info(
            "vector_store.client_created",
            mode="embedded" if self.embedded else "server",
            collection=self.collection,
        )

    @contextlib.contextmanager
    def _call(self, operation: str) -> Iterator[None]:
        """Serialise (embedded mode), time, and translate connection failures to a 503 error."""
        started = time.perf_counter()
        with self._lock:
            try:
                yield
            except _QDRANT_ERRORS as exc:
                log.exception("vector_store.call_failed", operation=operation)
                raise VectorStoreUnavailableError(
                    "The vector store is unreachable. Try again shortly."
                ) from exc
        log.debug(
            "vector_store.call",
            operation=operation,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )

    def ensure_collection(self) -> None:
        """Create the collection if missing; refuse to run on vectors of a different size."""
        if self._collection_ready:
            return
        with self._call("ensure_collection"):
            if self.client.collection_exists(self.collection):
                vectors = self.client.get_collection(self.collection).config.params.vectors
                existing = vectors.size if isinstance(vectors, models.VectorParams) else None
                if existing != self.dim:
                    raise RuntimeError(
                        f"Qdrant collection {self.collection!r} holds {existing}-dim vectors but "
                        f"EMBEDDING_MODEL produces {self.dim}-dim vectors. Re-index: delete the "
                        "collection (embedded mode: the DATA_DIR/qdrant folder) and re-upload "
                        "documents, or set EMBEDDING_MODEL back."
                    )
            else:
                self.client.create_collection(
                    self.collection,
                    vectors_config=models.VectorParams(
                        size=self.dim, distance=models.Distance.COSINE
                    ),
                )
                log.info("vector_store.collection_created", collection=self.collection)
            if not self.embedded:  # payload indexes are a no-op in embedded mode
                for field in _KEYWORD_FIELDS:
                    self.client.create_payload_index(
                        self.collection, field, field_schema=models.PayloadSchemaType.KEYWORD
                    )
        self._collection_ready = True

    def upsert_chunks(
        self,
        *,
        persona_id: str,
        document_id: str,
        filename: str,
        chunks: Sequence[str],
        vectors: Sequence[Sequence[float]],
    ) -> None:
        if len(chunks) != len(vectors):
            raise ValueError("chunks and vectors must have the same length")
        self.ensure_collection()
        points = [
            models.PointStruct(
                id=point_id(document_id, index),
                vector=list(vector),
                payload={
                    "persona_id": persona_id,
                    "document_id": document_id,
                    "chunk_index": index,
                    "filename": filename,
                    "text": text,
                },
            )
            for index, (text, vector) in enumerate(zip(chunks, vectors, strict=True))
        ]
        for start in range(0, len(points), UPSERT_BATCH_SIZE):
            with self._call("upsert"):
                self.client.upsert(
                    self.collection, points=points[start : start + UPSERT_BATCH_SIZE], wait=True
                )
        log.info("vector_store.upserted", document_id=document_id, points=len(points))

    def delete_document(self, document_id: str) -> None:
        self._delete(_match("document_id", document_id), "delete_document")

    def delete_persona(self, persona_id: str) -> None:
        self._delete(_match("persona_id", persona_id), "delete_persona")

    def _delete(self, selector: models.Filter, operation: str) -> None:
        self.ensure_collection()
        with self._call(operation):
            self.client.delete(
                self.collection,
                points_selector=models.FilterSelector(filter=selector),
                wait=True,
            )

    def search(
        self, *, persona_id: str, vector: Sequence[float], limit: int, min_score: float
    ) -> list[ChunkHit]:
        """Most similar chunks of one persona's documents, best first."""
        self.ensure_collection()
        with self._call("search"):
            points = self.client.query_points(
                self.collection,
                query=list(vector),
                query_filter=_match("persona_id", persona_id),
                limit=limit,
                score_threshold=min_score,
                with_payload=True,
            ).points
        return [
            ChunkHit(
                document_id=point.payload["document_id"],
                filename=point.payload["filename"],
                chunk_index=point.payload["chunk_index"],
                text=point.payload["text"],
                score=point.score,
            )
            for point in points
            if point.payload
        ]

    def count(self, *, persona_id: str | None = None, document_id: str | None = None) -> int:
        conditions = [
            models.FieldCondition(key=key, match=models.MatchValue(value=value))
            for key, value in (("persona_id", persona_id), ("document_id", document_id))
            if value is not None
        ]
        self.ensure_collection()
        with self._call("count"):
            return self.client.count(
                self.collection, count_filter=models.Filter(must=conditions), exact=True
            ).count

    def is_healthy(self) -> bool:
        try:
            self.ensure_collection()
            with self._call("health"):
                self.client.get_collections()
        except VectorStoreUnavailableError:
            return False
        return True

    def close(self) -> None:
        with self._lock:
            self.client.close()


@lru_cache
def get_vector_store() -> VectorStore:
    return VectorStore(get_settings(), get_embedder().dim)
