from sqlalchemy import func
from sqlmodel import Session, col, select

from app.db.models import Conversation, Message


class ChatRepository:
    """Conversations and their messages."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_conversation(self, conversation_id: str) -> Conversation | None:
        return self.session.get(Conversation, conversation_id)

    def list_conversations(
        self, persona_id: str, limit: int, offset: int
    ) -> tuple[list[Conversation], int]:
        condition = col(Conversation.persona_id) == persona_id
        items = self.session.exec(
            select(Conversation)
            .where(condition)
            .order_by(col(Conversation.updated_at).desc(), col(Conversation.id))
            .offset(offset)
            .limit(limit)
        ).all()
        total = self.session.exec(
            select(func.count()).select_from(Conversation).where(condition)
        ).one()
        return list(items), total

    def list_messages_newest_first(
        self, conversation_id: str, limit: int, offset: int
    ) -> tuple[list[Message], int]:
        condition = col(Message.conversation_id) == conversation_id
        items = self.session.exec(
            select(Message)
            .where(condition)
            .order_by(col(Message.created_at).desc(), col(Message.id))
            .offset(offset)
            .limit(limit)
        ).all()
        total = self.session.exec(select(func.count()).select_from(Message).where(condition)).one()
        return list(items), total

    def add(self, row: Conversation | Message) -> None:
        self.session.add(row)

    def delete_conversation(self, conversation: Conversation) -> None:
        # Messages go with it via ON DELETE CASCADE.
        self.session.delete(conversation)
