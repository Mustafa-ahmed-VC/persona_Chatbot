from typing import Any

from sqlalchemy import func, update
from sqlmodel import Session, col, select

from app.db.models import PersonaVersion, VersionStatus


class VersionRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, version_id: str) -> PersonaVersion | None:
        return self.session.get(PersonaVersion, version_id)

    def get_by_status(self, persona_id: str, status: VersionStatus) -> PersonaVersion | None:
        """Only for draft/published: partial unique indexes guarantee at most one row each."""
        return self.session.exec(
            select(PersonaVersion).where(
                col(PersonaVersion.persona_id) == persona_id,
                col(PersonaVersion.status) == status,
            )
        ).first()

    def list_history(
        self, persona_id: str, limit: int, offset: int
    ) -> tuple[list[PersonaVersion], int]:
        """Published + archived versions, newest first. The draft is served separately."""
        condition = (
            col(PersonaVersion.persona_id) == persona_id,
            col(PersonaVersion.status) != VersionStatus.DRAFT,
        )
        items = self.session.exec(
            select(PersonaVersion)
            .where(*condition)
            .order_by(col(PersonaVersion.version_no).desc())
            .offset(offset)
            .limit(limit)
        ).all()
        total = self.session.exec(
            select(func.count()).select_from(PersonaVersion).where(*condition)
        ).one()
        return list(items), total

    def next_version_no(self, persona_id: str) -> int:
        highest = self.session.exec(
            select(func.max(PersonaVersion.version_no)).where(
                col(PersonaVersion.persona_id) == persona_id
            )
        ).one()
        return (highest or 0) + 1

    def add(self, version: PersonaVersion) -> None:
        self.session.add(version)

    def update_draft_if_revision(
        self, draft_id: str, expected_revision: int, changes: dict[str, Any]
    ) -> bool:
        """Compare-and-swap in one UPDATE: applies only if nobody saved since `expected_revision`.
        Returns False on a stale revision (or if the row is no longer a draft)."""
        result = self.session.execute(
            update(PersonaVersion)
            .where(
                col(PersonaVersion.id) == draft_id,
                col(PersonaVersion.status) == VersionStatus.DRAFT,
                col(PersonaVersion.revision) == expected_revision,
            )
            .values(**changes, revision=col(PersonaVersion.revision) + 1)
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1
