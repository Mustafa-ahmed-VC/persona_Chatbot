"""Document upload, background ingestion (parse → chunk → embed → index) and deletion."""

import hashlib
import re
import shutil
import threading
from pathlib import Path, PureWindowsPath
from typing import BinaryIO

import structlog
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app.core.config import get_settings
from app.core.errors import (
    ConflictError,
    InvalidInputError,
    NotFoundError,
    PayloadTooLargeError,
    UnsupportedMediaTypeError,
    VectorStoreUnavailableError,
)
from app.db.models import Document, DocumentStatus, new_id
from app.db.session import get_engine
from app.rag.chunker import chunk_text
from app.rag.embedder import EmbeddingError, get_embedder
from app.rag.parsers import (
    ALLOWED_EXTENSIONS,
    DocumentParseError,
    FileTypeError,
    check_file_type,
    extract_text,
)
from app.rag.vector_store import get_vector_store
from app.repositories.document import DocumentRepository
from app.repositories.persona import PersonaRepository
from app.schemas.common import Page
from app.schemas.document import DocumentRead

log = structlog.get_logger(__name__)

_COPY_BLOCK_BYTES = 1024 * 1024
_MAX_FILENAME_CHARS = 255
_MAX_ERROR_CHARS = 1000
_FILENAME_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
NO_TEXT_ERROR = "No extractable text (scanned PDF? OCR is not supported in the POC)."
BUSY_MESSAGE = "A document is still being processed. Try again in a moment."

# ponytail: process-local registry of running ingestions (document_id -> persona_id). Deletes
# check it so vectors are never written for a document that is being removed. Needs a DB
# lease once there is more than one worker process.
_running: dict[str, str] = {}
_running_lock = threading.Lock()


def _is_running(*, document_id: str | None = None, persona_id: str | None = None) -> bool:
    with _running_lock:
        if document_id is not None:
            return document_id in _running
        return persona_id in _running.values()


def _clean_filename(raw: str | None) -> str:
    # PureWindowsPath strips both "/" and "\" directory parts a client may send.
    name = _FILENAME_CONTROL_CHARS.sub("", PureWindowsPath(raw or "").name).strip()
    if not name:
        raise InvalidInputError("The uploaded file has no name.")
    if len(name) > _MAX_FILENAME_CHARS:
        suffix = Path(name).suffix[:9]
        name = name[: _MAX_FILENAME_CHARS - len(suffix)] + suffix
    return name


def document_path(document: Document) -> Path:
    return get_settings().uploads_dir / document.persona_id / f"{document.id}.{document.ext}"


class IngestionService:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.documents = DocumentRepository(session)
        self.personas = PersonaRepository(session)

    def _require_persona(self, persona_id: str) -> None:
        if self.personas.get(persona_id) is None:
            raise NotFoundError("Persona not found.")

    def _require_document(self, persona_id: str, document_id: str) -> Document:
        self._require_persona(persona_id)
        document = self.documents.get(document_id)
        if document is None or document.persona_id != persona_id:
            raise NotFoundError("Document not found for this persona.")
        return document

    # ---- upload ---------------------------------------------------------------------------

    def upload(self, persona_id: str, raw_filename: str | None, stream: BinaryIO) -> DocumentRead:
        """Validate and store the file, create a `pending` row. The caller schedules
        run_ingestion(document.id) to do the actual processing."""
        log.info("document.upload", persona_id=persona_id)
        self._require_persona(persona_id)
        filename = _clean_filename(raw_filename)
        ext = Path(filename).suffix.lower().removeprefix(".")
        if ext not in ALLOWED_EXTENSIONS:
            raise UnsupportedMediaTypeError(
                f"Unsupported file type. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}."
            )

        settings = get_settings()
        folder = settings.uploads_dir / persona_id
        folder.mkdir(parents=True, exist_ok=True)
        document_id = new_id()
        partial = folder / f"{document_id}.part"
        final = folder / f"{document_id}.{ext}"
        try:
            size, sha256 = _receive(stream, partial, settings.max_upload_bytes)
            if size == 0:
                raise InvalidInputError("The uploaded file is empty.")
            try:
                check_file_type(partial, ext)
            except FileTypeError as exc:
                raise UnsupportedMediaTypeError(str(exc)) from exc
            if existing := self.documents.find_by_sha256(persona_id, sha256):
                raise ConflictError(
                    f"This file was already uploaded as '{existing.filename}'.",
                    details=[{"document_id": existing.id, "status": existing.status}],
                )
            partial.replace(final)
            document = Document(
                id=document_id,
                persona_id=persona_id,
                filename=filename,
                ext=ext,
                size_bytes=size,
                sha256=sha256,
                status=DocumentStatus.PENDING,
            )
            self.documents.add(document)
            try:
                self.session.commit()
            except IntegrityError as exc:
                self.session.rollback()
                log.warning("document.integrity_conflict", error=str(exc.orig))
                raise ConflictError(
                    "The same file was uploaded at the same moment, or the persona was deleted."
                ) from exc
        except Exception:
            partial.unlink(missing_ok=True)
            final.unlink(missing_ok=True)
            raise

        log.info("document.accepted", persona_id=persona_id, document_id=document_id, size=size)
        return DocumentRead.model_validate(document)

    # ---- read / delete --------------------------------------------------------------------

    def list_documents(self, persona_id: str, limit: int, offset: int) -> Page[DocumentRead]:
        self._require_persona(persona_id)
        items, total = self.documents.list_for_persona(persona_id, limit, offset)
        return Page(
            items=[DocumentRead.model_validate(item) for item in items],
            total=total,
            limit=limit,
            offset=offset,
        )

    def delete_document(self, persona_id: str, document_id: str) -> None:
        """Vectors first, then file, then row: if a step fails the row survives and the
        delete can simply be repeated (each step is idempotent)."""
        log.info("document.delete", persona_id=persona_id, document_id=document_id)
        document = self._require_document(persona_id, document_id)
        if _is_running(document_id=document_id):
            raise ConflictError(BUSY_MESSAGE)
        get_vector_store().delete_document(document_id)
        document_path(document).unlink(missing_ok=True)
        self.documents.delete(document)
        self.session.commit()
        log.info("document.deleted", persona_id=persona_id, document_id=document_id)

    def purge_persona_files(self, persona_id: str) -> None:
        """Remove a persona's vectors and uploads before its rows are deleted. Idempotent."""
        if _is_running(persona_id=persona_id):
            raise ConflictError(BUSY_MESSAGE)
        get_vector_store().delete_persona(persona_id)
        folder = get_settings().uploads_dir / persona_id
        if folder.exists():
            shutil.rmtree(folder)
        log.info("document.persona_files_purged", persona_id=persona_id)


def _receive(stream: BinaryIO, target: Path, max_bytes: int) -> tuple[int, str]:
    """Copy the upload to disk in blocks, hashing as it goes and stopping at the size cap."""
    digest = hashlib.sha256()
    size = 0
    with target.open("xb") as out:
        while block := stream.read(_COPY_BLOCK_BYTES):
            size += len(block)
            if size > max_bytes:
                raise PayloadTooLargeError(
                    f"File is larger than the {max_bytes // (1024 * 1024)} MB limit."
                )
            digest.update(block)
            out.write(block)
    return size, digest.hexdigest()


# ---- background ingestion -------------------------------------------------------------------


def run_ingestion(document_id: str) -> None:
    """Background task. Uses its own DB session (the request's is gone) and never raises:
    every outcome ends as `ready` or `failed` on the document row."""
    try:
        with Session(get_engine()) as session:
            _ingest(session, document_id)
    except Exception:
        log.exception("ingestion.crashed", document_id=document_id)
    finally:
        with _running_lock:
            _running.pop(document_id, None)


def _ingest(session: Session, document_id: str) -> None:
    documents = DocumentRepository(session)
    document = documents.get(document_id)
    if document is None:
        log.info("ingestion.skipped_missing", document_id=document_id)
        return
    with _running_lock:
        _running[document_id] = document.persona_id
    if not documents.transition(document_id, DocumentStatus.PENDING, DocumentStatus.PROCESSING):
        session.rollback()
        log.info("ingestion.skipped_not_pending", document_id=document_id)
        return
    session.commit()
    log.info("ingestion.started", persona_id=document.persona_id, document_id=document_id)

    try:
        chunk_count = _index(document)
    except (DocumentParseError, EmbeddingError) as exc:
        reason = str(exc)
    except VectorStoreUnavailableError:
        reason = "The vector store was unreachable. Delete the document and upload it again."
    except Exception:
        log.exception("ingestion.unexpected_error", document_id=document_id)
        reason = "Unexpected error while processing. See the server logs."
    else:
        if documents.transition(
            document_id,
            DocumentStatus.PROCESSING,
            DocumentStatus.READY,
            chunk_count=chunk_count,
            error="",
        ):
            session.commit()
            log.info("ingestion.ready", document_id=document_id, chunk_count=chunk_count)
            return
        # The row vanished while we worked (deleted outside the API): don't leave orphans.
        session.rollback()
        log.warning("ingestion.document_vanished", document_id=document_id)
        _discard_vectors(document_id)
        return

    log.info("ingestion.failed", document_id=document_id, reason=reason)
    _discard_vectors(document_id)  # a failed document must leave nothing searchable
    documents.transition(
        document_id,
        DocumentStatus.PROCESSING,
        DocumentStatus.FAILED,
        error=reason[:_MAX_ERROR_CHARS],
    )
    session.commit()


def _index(document: Document) -> int:
    text = extract_text(document_path(document), document.ext)
    if not text:
        raise DocumentParseError(NO_TEXT_ERROR)
    chunks = chunk_text(text)
    log.info("ingestion.chunked", document_id=document.id, chars=len(text), chunks=len(chunks))
    vectors = get_embedder().embed_passages(chunks)
    store = get_vector_store()
    # Clear earlier points first: deterministic IDs overwrite, but a shorter text would
    # leave stale high-index chunks behind.
    store.delete_document(document.id)
    store.upsert_chunks(
        persona_id=document.persona_id,
        document_id=document.id,
        filename=document.filename,
        chunks=chunks,
        vectors=vectors,
    )
    return len(chunks)


def _discard_vectors(document_id: str) -> None:
    try:
        get_vector_store().delete_document(document_id)
    except VectorStoreUnavailableError:
        log.warning("ingestion.vector_cleanup_failed", document_id=document_id)
