from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import StreamingResponse
from sqlmodel import Session

from app.db.session import get_session
from app.schemas.chat import ChatRequest, ConversationRead, MessageRead
from app.schemas.common import Page, PageParams
from app.services.chat import ChatService, stream_answer

router = APIRouter(tags=["chat"])

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def get_chat_service(session: Annotated[Session, Depends(get_session)]) -> ChatService:
    return ChatService(session)


Service = Annotated[ChatService, Depends(get_chat_service)]
Paging = Annotated[PageParams, Query()]


@router.post(
    "/personas/{persona_id}/chat",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
def chat(service: Service, persona_id: str, payload: ChatRequest) -> StreamingResponse:
    """Streams Server-Sent Events: `start` {conversation_id, user_message_id}, then `token`
    {text}..., then `done` {message_id, sources, provider, model, tokens, latency} or
    `error` {code, message}. Validation problems return a normal JSON error instead."""
    prepared = service.prepare(persona_id, payload)
    return StreamingResponse(
        stream_answer(prepared), media_type="text/event-stream", headers=SSE_HEADERS
    )


@router.get("/personas/{persona_id}/conversations")
def list_conversations(service: Service, persona_id: str, page: Paging) -> Page[ConversationRead]:
    """Most recently active first."""
    return service.list_conversations(persona_id, page.limit, page.offset)


@router.get("/conversations/{conversation_id}/messages")
def list_messages(service: Service, conversation_id: str, page: Paging) -> Page[MessageRead]:
    """Newest first: offset 0 is the latest message. Reverse a page to display it."""
    return service.list_messages(conversation_id, page.limit, page.offset)


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_conversation(service: Service, conversation_id: str) -> None:
    service.delete_conversation(conversation_id)
