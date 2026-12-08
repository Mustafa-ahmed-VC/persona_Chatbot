"""Chat with a persona's published version: retrieve → compose → stream → save.

Everything that can be rejected (unknown persona, not published, bad conversation id) is
checked in prepare(), before the response starts, so it returns a normal JSON error. From
then on the answer streams as Server-Sent Events, and failures arrive as an `error` event.
"""

import json
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import structlog
from sqlmodel import Session

from app.core.config import get_settings
from app.core.errors import (
    LlmUnavailableError,
    NotFoundError,
    PersonaNotPublishedError,
    VectorStoreUnavailableError,
)
from app.db.models import Conversation, Message, MessageRole, VersionStatus, utcnow
from app.db.session import get_engine
from app.llm.gateway import LlmStreamInterruptedError, get_llm_gateway
from app.rag.embedder import EmbeddingError, get_embedder
from app.rag.vector_store import ChunkHit, get_vector_store
from app.repositories.chat import ChatRepository
from app.repositories.document import DocumentRepository
from app.repositories.persona import PersonaRepository
from app.repositories.version import VersionRepository
from app.schemas.chat import ChatRequest, ConversationRead, MessageRead
from app.schemas.common import Page
from app.services.prompt_composer import PersonaSpec, Turn, compose

log = structlog.get_logger(__name__)

RETRIEVAL_TOP_K = 6
# ponytail: only the newest 50 messages are considered (the composer trims further by
# budget); Phase 6 summarises what falls off the end.
HISTORY_FETCH_LIMIT = 50
TITLE_MAX_CHARS = 80
_WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class PreparedChat:
    persona_id: str
    conversation_id: str
    user_message_id: str
    messages: list[dict[str, str]]
    sources: list[dict[str, Any]]


def _title(message: str) -> str:
    flat = _WHITESPACE.sub(" ", message).strip()
    return flat if len(flat) <= TITLE_MAX_CHARS else flat[: TITLE_MAX_CHARS - 1].rstrip() + "…"


def _source(hit: ChunkHit) -> dict[str, Any]:
    return {
        "document_id": hit.document_id,
        "filename": hit.filename,
        "chunk_index": hit.chunk_index,
        "score": round(hit.score, 4),
    }


class ChatService:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.personas = PersonaRepository(session)
        self.versions = VersionRepository(session)
        self.documents = DocumentRepository(session)
        self.chats = ChatRepository(session)

    def _require_persona_conversation(self, persona_id: str, conversation_id: str) -> Conversation:
        conversation = self.chats.get_conversation(conversation_id)
        if conversation is None or conversation.persona_id != persona_id:
            raise NotFoundError("Conversation not found for this persona.")
        return conversation

    def _require_conversation(self, conversation_id: str) -> Conversation:
        conversation = self.chats.get_conversation(conversation_id)
        if conversation is None:
            raise NotFoundError("Conversation not found.")
        return conversation

    # ---- chat -----------------------------------------------------------------------------

    def prepare(self, persona_id: str, request: ChatRequest) -> PreparedChat:
        log.info("chat.prepare", persona_id=persona_id, conversation_id=request.conversation_id)
        persona = self.personas.get(persona_id)
        if persona is None:
            raise NotFoundError("Persona not found.")
        live = self.versions.get_by_status(persona_id, VersionStatus.PUBLISHED)
        if live is None:
            raise PersonaNotPublishedError("Publish this persona before chatting with it.")

        conversation: Conversation | None = None
        recent: list[Message] = []
        if request.conversation_id is not None:
            conversation = self._require_persona_conversation(persona_id, request.conversation_id)
            recent, _ = self.chats.list_messages_newest_first(
                conversation.id, HISTORY_FETCH_LIMIT, 0
            )
        # Retrieval (embedding, maybe a first-time model load) runs before any write, so no
        # SQLite write transaction is held open meanwhile.
        excerpts = self._retrieve(persona_id, request.message)

        if conversation is None:
            conversation = Conversation(persona_id=persona_id, title=_title(request.message))
            self.chats.add(conversation)
            self.session.flush()  # conversation row first: the message's FK points at it
        # Retry: the last question went unanswered and is asked again -> reuse it.
        if recent and recent[0].role == MessageRole.USER and recent[0].content == request.message:
            user_message = recent.pop(0)
            log.info("chat.retry", conversation_id=conversation.id)
        else:
            user_message = Message(
                conversation_id=conversation.id, role=MessageRole.USER, content=request.message
            )
            self.chats.add(user_message)
        conversation.updated_at = utcnow()

        prompt = compose(
            PersonaSpec(
                name=persona.name,
                soul_md=live.soul_md,
                style_md=live.style_md,
                traits=live.traits,
                good_examples_md=live.good_examples_md,
                bad_examples_md=live.bad_examples_md,
            ),
            excerpts,
            [Turn(message.role, message.content) for message in reversed(recent)],
            request.message,
        )
        self.session.commit()  # the question is saved even if the model then fails
        log.info(
            "chat.prepared",
            conversation_id=conversation.id,
            version_no=live.version_no,
            excerpts=len(prompt.excerpts),
            history_turns=prompt.history_turns,
        )
        return PreparedChat(
            persona_id=persona_id,
            conversation_id=conversation.id,
            user_message_id=user_message.id,
            messages=prompt.messages,
            sources=[_source(hit) for hit in prompt.excerpts],
        )

    def _retrieve(self, persona_id: str, query: str) -> list[ChunkHit]:
        """Relevant chunks from the persona's ready documents. Retrieval problems never block
        a chat: the persona then answers from its Soul alone."""
        if not self.documents.has_ready(persona_id):
            return []
        try:
            vector = get_embedder().embed_query(query)
            hits = get_vector_store().search(
                persona_id=persona_id,
                vector=vector,
                limit=RETRIEVAL_TOP_K,
                min_score=get_settings().rag_min_score,
            )
        except (EmbeddingError, VectorStoreUnavailableError):
            log.warning("chat.retrieval_unavailable", persona_id=persona_id)
            return []
        # Ignore chunks of documents that aren't `ready` (e.g. interrupted ingestions).
        ready = self.documents.ready_ids(persona_id, {hit.document_id for hit in hits})
        return [hit for hit in hits if hit.document_id in ready]

    # ---- conversations --------------------------------------------------------------------

    def list_conversations(
        self, persona_id: str, limit: int, offset: int
    ) -> Page[ConversationRead]:
        if self.personas.get(persona_id) is None:
            raise NotFoundError("Persona not found.")
        items, total = self.chats.list_conversations(persona_id, limit, offset)
        return Page(
            items=[ConversationRead.model_validate(item) for item in items],
            total=total,
            limit=limit,
            offset=offset,
        )

    def list_messages(self, conversation_id: str, limit: int, offset: int) -> Page[MessageRead]:
        self._require_conversation(conversation_id)
        items, total = self.chats.list_messages_newest_first(conversation_id, limit, offset)
        return Page(
            items=[MessageRead.model_validate(item) for item in items],
            total=total,
            limit=limit,
            offset=offset,
        )

    def delete_conversation(self, conversation_id: str) -> None:
        log.info("chat.delete_conversation", conversation_id=conversation_id)
        self.chats.delete_conversation(self._require_conversation(conversation_id))
        self.session.commit()


# ---- streaming --------------------------------------------------------------------------------


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def stream_answer(prepared: PreparedChat) -> Iterator[str]:
    """SSE events: start → token* → done, or start → token* → error. Only a complete answer
    is saved; a failed or abandoned one leaves the question unanswered, ready to retry."""
    yield _sse(
        "start",
        {"conversation_id": prepared.conversation_id, "user_message_id": prepared.user_message_id},
    )
    started = time.perf_counter()
    try:
        stream = get_llm_gateway().open_chat_stream(prepared.messages)
    except LlmUnavailableError as exc:
        yield _sse("error", {"code": exc.code, "message": exc.message})
        return

    parts: list[str] = []
    try:
        for text in stream:
            parts.append(text)
            yield _sse("token", {"text": text})
    except LlmStreamInterruptedError:
        yield _sse(
            "error",
            {"code": "LLM_INTERRUPTED", "message": "The answer was cut off. Retry to ask again."},
        )
        return
    finally:
        stream.close()  # also runs when the client disconnects mid-answer

    latency_ms = round((time.perf_counter() - started) * 1000)
    try:
        message_id = _save_answer(prepared, "".join(parts), stream, latency_ms)
    except Exception:
        log.exception("chat.save_failed", conversation_id=prepared.conversation_id)
        yield _sse("error", {"code": "INTERNAL_ERROR", "message": "The answer couldn't be saved."})
        return

    log.info(
        "chat.answered",
        conversation_id=prepared.conversation_id,
        provider=stream.provider,
        model=stream.model,
        tokens_in=stream.tokens_in,
        tokens_out=stream.tokens_out,
        latency_ms=latency_ms,
        answer_chars=sum(map(len, parts)),
    )
    yield _sse(
        "done",
        {
            "message_id": message_id,
            "sources": prepared.sources,
            "provider": stream.provider,
            "model": stream.model,
            "tokens_in": stream.tokens_in,
            "tokens_out": stream.tokens_out,
            "latency_ms": latency_ms,
        },
    )


def _save_answer(prepared: PreparedChat, content: str, stream: Any, latency_ms: int) -> str:
    # Own session: the request's session isn't guaranteed to outlive the streaming response.
    with Session(get_engine()) as session:
        message = Message(
            conversation_id=prepared.conversation_id,
            role=MessageRole.ASSISTANT,
            content=content,
            sources_json=prepared.sources,
            provider=stream.provider,
            model=stream.model,
            tokens_in=stream.tokens_in,
            tokens_out=stream.tokens_out,
            latency_ms=latency_ms,
        )
        session.add(message)
        conversation = session.get(Conversation, prepared.conversation_id)
        if conversation is not None:
            conversation.updated_at = utcnow()
        session.commit()
        return message.id
