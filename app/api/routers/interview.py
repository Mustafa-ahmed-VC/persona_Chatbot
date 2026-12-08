from typing import Annotated

from fastapi import APIRouter, Depends
from sqlmodel import Session

from app.db.session import get_session
from app.schemas.interview import InterviewBatch, InterviewResult, InterviewSubmit
from app.services.interview import InterviewService

router = APIRouter(prefix="/personas/{persona_id}/interview", tags=["interview"])


def get_interview_service(session: Annotated[Session, Depends(get_session)]) -> InterviewService:
    return InterviewService(session)


Service = Annotated[InterviewService, Depends(get_interview_service)]


@router.get("/next")
def next_batch(service: Service, persona_id: str) -> InterviewBatch:
    """Up to 5 questions about the open issues (conflicts first). Related issues may share one
    question; answer all issues of a question together. Empty `questions` = nothing left."""
    return service.next_batch(persona_id)


@router.post("/answers")
def submit_answers(service: Service, persona_id: str, payload: InterviewSubmit) -> InterviewResult:
    """Answer and/or skip questions of the current batch. Each answer rewrites the affected
    draft section; an unclear answer gets one follow-up question instead of resolving."""
    return service.submit(persona_id, payload)
