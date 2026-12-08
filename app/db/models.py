"""SQLModel table models. Every change here ships with an Alembic migration."""

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, CheckConstraint, Index, UniqueConstraint, text
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return str(uuid.uuid4())


class VersionStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class DocumentStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class DraftStatus(StrEnum):
    IDLE = "idle"
    RUNNING = "running"
    FAILED = "failed"


class IssueType(StrEnum):
    GAP = "gap"
    VAGUE = "vague"
    CONFLICT = "conflict"


class IssueStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"
    SKIPPED = "skipped"


class _Timestamped(SQLModel):
    created_at: datetime = Field(default_factory=utcnow, nullable=False)
    # onupdate is a Core column default, so it also fires for bulk update() statements.
    updated_at: datetime = Field(
        default_factory=utcnow, nullable=False, sa_column_kwargs={"onupdate": utcnow}
    )


class Persona(_Timestamped, table=True):
    __tablename__ = "personas"
    # Case-insensitive uniqueness; lower() exists in both SQLite and Postgres.
    __table_args__ = (Index("uq_personas_name_lower", text("lower(name)"), unique=True),)

    id: str = Field(default_factory=new_id, primary_key=True, max_length=36)
    name: str = Field(max_length=80)
    description: str = Field(default="", max_length=2000)
    # Auto-draft job state. No CHECK constraint: adding one to this existing SQLite table
    # forces a table rebuild, which would drop the lower(name) expression index.
    draft_status: str = Field(default=DraftStatus.IDLE, max_length=16)  # a DraftStatus value
    draft_error: str = Field(default="", max_length=1000)
    drafted_at: datetime | None = None  # last successful auto-draft; unlocks manual editing
    draft_progress: str = Field(default="", max_length=200)  # while running, e.g. "Reading 3 of 9"
    # Parts the last successful auto-draft had to skip (it still finished without them).
    draft_warnings: list[str] = Field(default_factory=list, sa_type=JSON, nullable=False)


class PersonaVersion(_Timestamped, table=True):
    """One persona snapshot. The live version is the single `published` row; there is no
    pointer column on personas, so the two tables never reference each other."""

    __tablename__ = "persona_versions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'published', 'archived')", name="ck_persona_versions_status"
        ),
        UniqueConstraint("persona_id", "version_no", name="uq_persona_versions_number"),
        # The database itself guarantees at most one draft and one live version per persona.
        Index(
            "uq_persona_versions_one_draft",
            "persona_id",
            unique=True,
            sqlite_where=text("status = 'draft'"),
            postgresql_where=text("status = 'draft'"),
        ),
        Index(
            "uq_persona_versions_one_published",
            "persona_id",
            unique=True,
            sqlite_where=text("status = 'published'"),
            postgresql_where=text("status = 'published'"),
        ),
    )

    id: str = Field(default_factory=new_id, primary_key=True, max_length=36)
    persona_id: str = Field(foreign_key="personas.id", ondelete="CASCADE", index=True)
    version_no: int | None = None  # null while draft; 1, 2, 3... once published
    status: str = Field(max_length=16)  # a VersionStatus value
    soul_md: str = ""
    style_md: str = ""
    traits: dict[str, Any] = Field(default_factory=dict, sa_type=JSON, nullable=False)
    good_examples_md: str = ""
    bad_examples_md: str = ""
    note: str = Field(default="", max_length=500)
    revision: int = 1  # bumped on every draft edit; optimistic-concurrency token


class Document(_Timestamped, table=True):
    """An uploaded source file. The file lives at uploads/{persona_id}/{id}.{ext}; its chunks
    and vectors live in Qdrant, keyed by document_id."""

    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'processing', 'ready', 'failed')", name="ck_documents_status"
        ),
        UniqueConstraint("persona_id", "sha256", name="uq_documents_persona_sha256"),
    )

    id: str = Field(default_factory=new_id, primary_key=True, max_length=36)
    persona_id: str = Field(foreign_key="personas.id", ondelete="CASCADE", index=True)
    filename: str = Field(max_length=255)  # original name, display only; never used as a path
    ext: str = Field(max_length=8)
    size_bytes: int
    sha256: str = Field(max_length=64)
    status: str = Field(default=DocumentStatus.PENDING, max_length=16)  # a DocumentStatus value
    error: str = Field(default="", max_length=1000)
    chunk_count: int = 0


class DocumentNotes(_Timestamped, table=True):
    """Auto-draft's verified notes for one part of a document, kept so a regenerate only
    reads parts it hasn't read yet. A different map_version (prompt or part size changed)
    means the part is read again. Rows go with their document (ON DELETE CASCADE)."""

    __tablename__ = "document_notes"

    document_id: str = Field(foreign_key="documents.id", ondelete="CASCADE", primary_key=True)
    part: int = Field(primary_key=True)  # 1-based
    map_version: str = Field(max_length=32)
    notes_json: list[dict[str, str]] = Field(default_factory=list, sa_type=JSON, nullable=False)


class PersonaIssue(_Timestamped, table=True):
    """Something auto-draft found missing, vague or contradictory in the documents. Evidence
    quotes are copied from verified notes, never written by the model."""

    __tablename__ = "persona_issues"
    __table_args__ = (
        CheckConstraint("type IN ('gap', 'vague', 'conflict')", name="ck_persona_issues_type"),
        CheckConstraint(
            "status IN ('open', 'resolved', 'skipped')", name="ck_persona_issues_status"
        ),
        Index("ix_persona_issues_persona_status", "persona_id", "status"),
    )

    id: str = Field(default_factory=new_id, primary_key=True, max_length=36)
    persona_id: str = Field(foreign_key="personas.id", ondelete="CASCADE")
    version_id: str = Field(foreign_key="persona_versions.id", ondelete="CASCADE")  # the draft
    type: str = Field(max_length=16)  # an IssueType value
    section: str = Field(max_length=64)  # a Soul/Style heading of the draft, e.g. "Worldview"
    description: str = Field(max_length=2000)
    # [{"quote", "document_id", "filename"}]
    evidence_json: list[dict[str, Any]] = Field(default_factory=list, sa_type=JSON, nullable=False)
    status: str = Field(default=IssueStatus.OPEN, max_length=16)  # an IssueStatus value
    # Interview: the question waiting for an answer ("" = not asked yet). Issues the model
    # asks about together share question_group and are answered with one answer.
    question: str = Field(default="", max_length=2000)
    question_group: str = Field(default="", max_length=36)
    # [{"question", "answer"}] in order; more than one entry means a follow-up was asked.
    exchanges_json: list[dict[str, str]] = Field(default_factory=list, sa_type=JSON, nullable=False)


class Conversation(_Timestamped, table=True):
    """updated_at is bumped on every message, so lists sort by recent activity."""

    __tablename__ = "conversations"
    __table_args__ = (Index("ix_conversations_persona_updated", "persona_id", "updated_at"),)

    id: str = Field(default_factory=new_id, primary_key=True, max_length=36)
    persona_id: str = Field(foreign_key="personas.id", ondelete="CASCADE")
    title: str = Field(max_length=120)


class Message(_Timestamped, table=True):
    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant')", name="ck_messages_role"),
        Index("ix_messages_conversation_created", "conversation_id", "created_at"),
    )

    id: str = Field(default_factory=new_id, primary_key=True, max_length=36)
    conversation_id: str = Field(foreign_key="conversations.id", ondelete="CASCADE")
    role: str = Field(max_length=16)  # a MessageRole value
    content: str
    # Assistant messages only: retrieved chunks and the model call that produced the answer.
    sources_json: list[dict[str, Any]] = Field(default_factory=list, sa_type=JSON, nullable=False)
    provider: str | None = Field(default=None, max_length=32)
    model: str | None = Field(default=None, max_length=128)
    tokens_in: int | None = None
    tokens_out: int | None = None
    latency_ms: int | None = None
