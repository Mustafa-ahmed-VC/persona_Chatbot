from sqlalchemy import and_, func, update
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import Select

from app.db.models import DraftStatus, Persona, PersonaVersion, VersionStatus

PersonaWithLive = tuple[Persona, PersonaVersion | None]


class PersonaRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def _with_live_version(self) -> Select[tuple[Persona, PersonaVersion]]:
        """Persona joined to its published version (if any) in one query: no N+1 on lists."""
        return select(Persona, PersonaVersion).outerjoin(
            PersonaVersion,
            and_(
                col(PersonaVersion.persona_id) == col(Persona.id),
                col(PersonaVersion.status) == VersionStatus.PUBLISHED,
            ),
        )

    def get(self, persona_id: str) -> Persona | None:
        return self.session.get(Persona, persona_id)

    def get_with_live(self, persona_id: str) -> PersonaWithLive | None:
        row = self.session.exec(
            self._with_live_version().where(col(Persona.id) == persona_id)
        ).first()
        return (row[0], row[1]) if row else None

    def list_with_live(self, limit: int, offset: int) -> tuple[list[PersonaWithLive], int]:
        rows = self.session.exec(
            self._with_live_version()
            .order_by(func.lower(Persona.name), col(Persona.id))
            .offset(offset)
            .limit(limit)
        ).all()
        total = self.session.exec(select(func.count()).select_from(Persona)).one()
        return [(persona, live) for persona, live in rows], total

    def name_taken(self, name: str, exclude_id: str | None = None) -> bool:
        query = select(Persona.id).where(func.lower(Persona.name) == name.lower())
        if exclude_id is not None:
            query = query.where(col(Persona.id) != exclude_id)
        return self.session.exec(query).first() is not None

    def add(self, persona: Persona) -> None:
        self.session.add(persona)

    def start_drafting(self, persona_id: str) -> bool:
        """Compare-and-swap to `running`: False if a draft job already runs (double click)."""
        result = self.session.execute(
            update(Persona)
            .where(col(Persona.id) == persona_id, col(Persona.draft_status) != DraftStatus.RUNNING)
            .values(
                draft_status=DraftStatus.RUNNING,
                draft_error="",
                draft_progress="Starting…",
                draft_warnings=[],
            )
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1

    def set_draft_progress(self, persona_id: str, progress: str) -> None:
        """Only while the job runs, so a late update never outlives it."""
        self.session.execute(
            update(Persona)
            .where(col(Persona.id) == persona_id, col(Persona.draft_status) == DraftStatus.RUNNING)
            .values(draft_progress=progress)
            .execution_options(synchronize_session=False)
        )

    def stop_drafting(self, persona_id: str | None, status: DraftStatus, error: str) -> int:
        """Move running draft jobs (one persona's, or all when persona_id is None) to `status`.
        Returns how many rows changed."""
        query = update(Persona).where(col(Persona.draft_status) == DraftStatus.RUNNING)
        if persona_id is not None:
            query = query.where(col(Persona.id) == persona_id)
        result = self.session.execute(
            query.values(
                draft_status=status, draft_error=error, draft_progress=""
            ).execution_options(synchronize_session=False)
        )
        return result.rowcount

    def delete(self, persona: Persona) -> None:
        # persona_versions and documents rows go with it via ON DELETE CASCADE (the
        # foreign_keys pragma is on).
        self.session.delete(persona)
