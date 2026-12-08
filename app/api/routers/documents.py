from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Query, UploadFile, status
from sqlmodel import Session

from app.db.session import get_session
from app.schemas.common import Page, PageParams
from app.schemas.document import DocumentRead
from app.services.ingestion import IngestionService, run_ingestion

router = APIRouter(prefix="/personas/{persona_id}/documents", tags=["documents"])


def get_ingestion_service(session: Annotated[Session, Depends(get_session)]) -> IngestionService:
    return IngestionService(session)


Service = Annotated[IngestionService, Depends(get_ingestion_service)]


@router.post("", status_code=status.HTTP_202_ACCEPTED)
def upload_document(
    service: Service, persona_id: str, file: UploadFile, background_tasks: BackgroundTasks
) -> DocumentRead:
    """Stores the file and returns it as `pending`; poll the list for `ready` / `failed`."""
    document = service.upload(persona_id, file.filename, file.file)
    background_tasks.add_task(run_ingestion, document.id)
    return document


@router.get("")
def list_documents(
    service: Service, persona_id: str, page: Annotated[PageParams, Query()]
) -> Page[DocumentRead]:
    return service.list_documents(persona_id, page.limit, page.offset)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(service: Service, persona_id: str, document_id: str) -> None:
    service.delete_document(persona_id, document_id)
