from sqlalchemy import func, update
from sqlmodel import Session, col, select

from app.db.models import Document, DocumentNotes, DocumentStatus


class DocumentRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, document_id: str) -> Document | None:
        return self.session.get(Document, document_id)

    def find_by_sha256(self, persona_id: str, sha256: str) -> Document | None:
        return self.session.exec(
            select(Document).where(
                col(Document.persona_id) == persona_id, col(Document.sha256) == sha256
            )
        ).first()

    def list_for_persona(
        self, persona_id: str, limit: int, offset: int
    ) -> tuple[list[Document], int]:
        condition = col(Document.persona_id) == persona_id
        items = self.session.exec(
            select(Document)
            .where(condition)
            .order_by(col(Document.created_at).desc(), col(Document.id))
            .offset(offset)
            .limit(limit)
        ).all()
        total = self.session.exec(select(func.count()).select_from(Document).where(condition)).one()
        return list(items), total

    def has_ready(self, persona_id: str) -> bool:
        return (
            self.session.exec(
                select(Document.id).where(
                    col(Document.persona_id) == persona_id,
                    col(Document.status) == DocumentStatus.READY,
                )
            ).first()
            is not None
        )

    def has_busy(self, persona_id: str) -> bool:
        """Any document still pending or processing."""
        return (
            self.session.exec(
                select(Document.id).where(
                    col(Document.persona_id) == persona_id,
                    col(Document.status).in_((DocumentStatus.PENDING, DocumentStatus.PROCESSING)),
                )
            ).first()
            is not None
        )

    def list_ready(self, persona_id: str) -> list[Document]:
        """All ready documents, oldest first. Unpaged: the auto-draft input cap bounds them."""
        return list(
            self.session.exec(
                select(Document)
                .where(
                    col(Document.persona_id) == persona_id,
                    col(Document.status) == DocumentStatus.READY,
                )
                .order_by(col(Document.created_at), col(Document.id))
            ).all()
        )

    def ready_ids(self, persona_id: str, document_ids: set[str]) -> set[str]:
        """The subset of document_ids that belong to the persona and are `ready`."""
        if not document_ids:
            return set()
        return set(
            self.session.exec(
                select(Document.id).where(
                    col(Document.persona_id) == persona_id,
                    col(Document.status) == DocumentStatus.READY,
                    col(Document.id).in_(document_ids),
                )
            ).all()
        )

    def cached_notes(
        self, document_ids: list[str], map_version: str
    ) -> dict[tuple[str, int], list[dict[str, str]]]:
        """Auto-draft notes already read for these documents, keyed (document_id, part)."""
        if not document_ids:
            return {}
        rows = self.session.exec(
            select(DocumentNotes).where(
                col(DocumentNotes.document_id).in_(document_ids),
                col(DocumentNotes.map_version) == map_version,
            )
        ).all()
        return {(row.document_id, row.part): row.notes_json for row in rows}

    def save_notes(
        self, document_id: str, part: int, map_version: str, notes: list[dict[str, str]]
    ) -> None:
        self.session.merge(
            DocumentNotes(
                document_id=document_id, part=part, map_version=map_version, notes_json=notes
            )
        )

    def add(self, document: Document) -> None:
        self.session.add(document)

    def delete(self, document: Document) -> None:
        self.session.delete(document)

    def transition(
        self,
        document_id: str,
        from_status: DocumentStatus,
        to_status: DocumentStatus,
        **values: object,
    ) -> bool:
        """Compare-and-swap status change in one UPDATE. False if the row is gone or has moved
        on, so a background job never resurrects or overwrites a document it lost."""
        result = self.session.execute(
            update(Document)
            .where(col(Document.id) == document_id, col(Document.status) == from_status)
            .values(status=to_status, **values)
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1
