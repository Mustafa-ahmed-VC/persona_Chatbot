from collections.abc import Collection, Sequence

from sqlalchemy import case, delete, func, update
from sqlmodel import Session, col, select

from app.db.models import IssueType, PersonaIssue

# Interview order: conflicts first, then gaps, then vague points.
_PRIORITY = case(
    {IssueType.CONFLICT: 0, IssueType.GAP: 1, IssueType.VAGUE: 2},
    value=col(PersonaIssue.type),
    else_=3,
)


class IssueRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list_for_persona(
        self, persona_id: str, status: str | None, limit: int, offset: int
    ) -> tuple[list[PersonaIssue], int]:
        conditions = [col(PersonaIssue.persona_id) == persona_id]
        if status is not None:
            conditions.append(col(PersonaIssue.status) == status)
        items = self.session.exec(
            select(PersonaIssue)
            .where(*conditions)
            .order_by(_PRIORITY, col(PersonaIssue.created_at), col(PersonaIssue.id))
            .offset(offset)
            .limit(limit)
        ).all()
        total = self.session.exec(
            select(func.count()).select_from(PersonaIssue).where(*conditions)
        ).one()
        return list(items), total

    def get_many(self, persona_id: str, issue_ids: Collection[str]) -> dict[str, PersonaIssue]:
        """The persona's issues among issue_ids, by id (ids of other personas are left out)."""
        rows = self.session.exec(
            select(PersonaIssue).where(
                col(PersonaIssue.persona_id) == persona_id, col(PersonaIssue.id).in_(issue_ids)
            )
        ).all()
        return {row.id: row for row in rows}

    def set_question_if_unasked(self, issue_id: str, question: str, group: str) -> bool:
        """Compare-and-swap: a question generated in another tab first is kept, not replaced."""
        result = self.session.execute(
            update(PersonaIssue)
            .where(col(PersonaIssue.id) == issue_id, col(PersonaIssue.question) == "")
            .values(question=question, question_group=group)
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1

    def replace_for_persona(self, persona_id: str, issues: Sequence[PersonaIssue]) -> None:
        """A new draft brings a new issue list; the old one described the replaced draft."""
        self.session.execute(delete(PersonaIssue).where(col(PersonaIssue.persona_id) == persona_id))
        self.session.add_all(issues)
