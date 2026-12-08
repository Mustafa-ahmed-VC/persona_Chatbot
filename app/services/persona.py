from collections.abc import Iterator
from contextlib import contextmanager

import structlog
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app.core.errors import ConflictError, NotFoundError
from app.db.models import DraftStatus, Persona, PersonaVersion, VersionStatus
from app.repositories.persona import PersonaRepository, PersonaWithLive
from app.repositories.version import VersionRepository
from app.schemas.common import Page
from app.schemas.persona import (
    DEFAULT_TRAITS,
    DraftUpdate,
    PersonaCreate,
    PersonaRead,
    PersonaUpdate,
    VersionRead,
    VersionSummary,
)
from app.services.ingestion import IngestionService

log = structlog.get_logger(__name__)

REQUIRED_TO_PUBLISH = ("soul_md", "style_md")
DRAFT_RUNNING_MESSAGE = "Auto-draft is running for this persona. Wait until it finishes."
NOT_DRAFTED_MESSAGE = "Generate a draft from this persona's documents first (Documents page)."


def _to_read(row: PersonaWithLive) -> PersonaRead:
    persona, live = row
    return PersonaRead(
        id=persona.id,
        name=persona.name,
        description=persona.description,
        active_version_id=live.id if live else None,
        active_version_no=live.version_no if live else None,
        draft_status=persona.draft_status,
        draft_error=persona.draft_error,
        drafted_at=persona.drafted_at,
        draft_progress=persona.draft_progress,
        draft_warnings=persona.draft_warnings,
        draft_editable=persona.draft_status != DraftStatus.RUNNING
        and (persona.drafted_at is not None or live is not None),
        created_at=persona.created_at,
        updated_at=persona.updated_at,
    )


class PersonaService:
    """Personas and their versions. Lifecycle: draft --publish--> published --> archived,
    and rollback turns an archived version back into the published one. The draft is
    never touched by rollback, so unpublished edits are never lost."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.personas = PersonaRepository(session)
        self.versions = VersionRepository(session)

    @contextmanager
    def _unique_violation_as_conflict(self, message: str) -> Iterator[None]:
        """Backstop for races the pre-checks can't see (two requests at the same instant):
        the database constraint wins and the client gets a 409, not a 500."""
        try:
            yield
        except IntegrityError as exc:
            self.session.rollback()
            log.warning("persona.integrity_conflict", error=str(exc.orig))
            raise ConflictError(message) from exc

    def _require_persona(self, persona_id: str) -> Persona:
        persona = self.personas.get(persona_id)
        if persona is None:
            raise NotFoundError("Persona not found.")
        return persona

    @staticmethod
    def _ensure_not_drafting(persona: Persona) -> None:
        if persona.draft_status == DraftStatus.RUNNING:
            raise ConflictError(DRAFT_RUNNING_MESSAGE)

    def _require_draft(self, persona_id: str) -> PersonaVersion:
        self._require_persona(persona_id)
        draft = self.versions.get_by_status(persona_id, VersionStatus.DRAFT)
        if draft is None:
            # Every write path keeps exactly one draft; reaching this means data was edited by hand.
            log.error("persona.draft_missing", persona_id=persona_id)
            raise ConflictError("This persona has no draft. Its data is inconsistent.")
        return draft

    def _read(self, persona_id: str) -> PersonaRead:
        row = self.personas.get_with_live(persona_id)
        if row is None:
            raise NotFoundError("Persona not found.")
        return _to_read(row)

    def _ensure_name_free(self, name: str, exclude_id: str | None = None) -> None:
        if self.personas.name_taken(name, exclude_id):
            raise ConflictError(f"A persona named '{name}' already exists.")

    # ---- personas -------------------------------------------------------------------------

    def list_personas(self, limit: int, offset: int) -> Page[PersonaRead]:
        rows, total = self.personas.list_with_live(limit, offset)
        return Page(items=[_to_read(row) for row in rows], total=total, limit=limit, offset=offset)

    def get_persona(self, persona_id: str) -> PersonaRead:
        return self._read(persona_id)

    def create_persona(self, data: PersonaCreate) -> PersonaRead:
        log.info("persona.create")
        self._ensure_name_free(data.name)
        persona = Persona(name=data.name, description=data.description)
        draft = PersonaVersion(
            persona_id=persona.id, status=VersionStatus.DRAFT, traits=DEFAULT_TRAITS.model_dump()
        )
        with self._unique_violation_as_conflict(f"A persona named '{data.name}' already exists."):
            self.personas.add(persona)
            self.session.flush()  # persona row first: the draft's FK points at it
            self.versions.add(draft)
            self.session.commit()
        log.info("persona.created", persona_id=persona.id)
        return self._read(persona.id)

    def update_persona(self, persona_id: str, data: PersonaUpdate) -> PersonaRead:
        log.info("persona.update", persona_id=persona_id)
        persona = self._require_persona(persona_id)
        changes = data.model_dump(exclude_unset=True, exclude_none=True)
        if "name" in changes:
            self._ensure_name_free(changes["name"], exclude_id=persona_id)
        for field, value in changes.items():
            setattr(persona, field, value)
        with self._unique_violation_as_conflict("A persona with that name already exists."):
            self.session.commit()
        return self._read(persona_id)

    def delete_persona(self, persona_id: str) -> None:
        """Vectors and files go first; if that fails the persona survives and the delete
        can be repeated. Rows (versions, documents) then cascade in the database."""
        log.info("persona.delete", persona_id=persona_id)
        persona = self._require_persona(persona_id)
        self._ensure_not_drafting(persona)
        IngestionService(self.session).purge_persona_files(persona_id)
        self.personas.delete(persona)
        self.session.commit()
        log.info("persona.deleted", persona_id=persona_id)

    # ---- draft ----------------------------------------------------------------------------

    def get_draft(self, persona_id: str) -> VersionRead:
        return VersionRead.model_validate(self._require_draft(persona_id))

    def update_draft(self, persona_id: str, data: DraftUpdate) -> VersionRead:
        log.info("persona.draft_update", persona_id=persona_id, revision=data.revision)
        persona = self._require_persona(persona_id)
        self._ensure_not_drafting(persona)
        # Documents first: manual editing opens after the first auto-draft. Personas published
        # before auto-draft existed stay editable.
        if persona.drafted_at is None and (
            self.versions.get_by_status(persona_id, VersionStatus.PUBLISHED) is None
        ):
            raise ConflictError(NOT_DRAFTED_MESSAGE)
        draft = self._require_draft(persona_id)
        changes = data.model_dump(exclude_unset=True, exclude_none=True, exclude={"revision"})
        if not changes:
            return VersionRead.model_validate(draft)
        if not self.versions.update_draft_if_revision(draft.id, data.revision, changes):
            log.info(
                "persona.draft_stale",
                persona_id=persona_id,
                sent_revision=data.revision,
                current_revision=draft.revision,
            )
            raise ConflictError(
                "The draft was changed elsewhere (another tab?). Reload it and redo your edit.",
                details=[{"field": "revision", "current_revision": draft.revision}],
            )
        self.session.commit()
        self.session.refresh(draft)
        return VersionRead.model_validate(draft)

    # ---- versions -------------------------------------------------------------------------

    def publish(self, persona_id: str) -> VersionRead:
        log.info("persona.publish", persona_id=persona_id)
        self._ensure_not_drafting(self._require_persona(persona_id))
        draft = self._require_draft(persona_id)
        missing = [field for field in REQUIRED_TO_PUBLISH if not getattr(draft, field).strip()]
        if missing:
            raise ConflictError(
                "Soul and Style must both be filled in before publishing.",
                details=[{"field": field, "message": "is empty"} for field in missing],
            )

        with self._unique_violation_as_conflict(
            "Another publish or rollback ran at the same time. Reload and try again."
        ):
            # Explicit flushes keep the statement order fixed. Within one flush SQLAlchemy
            # orders UPDATEs by primary key, which could briefly leave two published rows
            # and trip the one-published unique index.
            live = self.versions.get_by_status(persona_id, VersionStatus.PUBLISHED)
            if live is not None:
                live.status = VersionStatus.ARCHIVED
                self.session.flush()
            draft.status = VersionStatus.PUBLISHED
            draft.version_no = self.versions.next_version_no(persona_id)
            self.session.flush()
            self.versions.add(
                PersonaVersion(
                    persona_id=persona_id,
                    status=VersionStatus.DRAFT,
                    soul_md=draft.soul_md,
                    style_md=draft.style_md,
                    traits=dict(draft.traits),
                    good_examples_md=draft.good_examples_md,
                    bad_examples_md=draft.bad_examples_md,
                )
            )
            self.session.commit()

        self.session.refresh(draft)
        log.info(
            "persona.published",
            persona_id=persona_id,
            version_id=draft.id,
            version_no=draft.version_no,
        )
        return VersionRead.model_validate(draft)

    def list_versions(self, persona_id: str, limit: int, offset: int) -> Page[VersionSummary]:
        self._require_persona(persona_id)
        items, total = self.versions.list_history(persona_id, limit, offset)
        return Page(
            items=[VersionSummary.model_validate(item) for item in items],
            total=total,
            limit=limit,
            offset=offset,
        )

    def rollback(self, persona_id: str, version_id: str) -> VersionRead:
        log.info("persona.rollback", persona_id=persona_id, version_id=version_id)
        self._require_persona(persona_id)
        target = self.versions.get(version_id)
        if target is None or target.persona_id != persona_id:
            raise NotFoundError("Version not found for this persona.")
        if target.status == VersionStatus.PUBLISHED:
            raise ConflictError("This version is already live.")
        if target.status == VersionStatus.DRAFT:
            raise ConflictError("A draft can't be rolled back to. Publish it instead.")

        with self._unique_violation_as_conflict(
            "Another publish or rollback ran at the same time. Reload and try again."
        ):
            live = self.versions.get_by_status(persona_id, VersionStatus.PUBLISHED)
            if live is not None:
                live.status = VersionStatus.ARCHIVED
                self.session.flush()  # free the one-published slot before taking it
            target.status = VersionStatus.PUBLISHED
            self.session.commit()

        self.session.refresh(target)
        log.info(
            "persona.rolled_back",
            persona_id=persona_id,
            version_id=target.id,
            version_no=target.version_no,
        )
        return VersionRead.model_validate(target)
