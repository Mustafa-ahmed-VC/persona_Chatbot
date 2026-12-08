from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Query, status
from sqlmodel import Session

from app.db.session import get_session
from app.schemas.common import Page, PageParams
from app.schemas.draft import IssueRead, IssueStatusFilter
from app.schemas.persona import (
    DraftUpdate,
    PersonaCreate,
    PersonaRead,
    PersonaUpdate,
    VersionRead,
    VersionSummary,
)
from app.services.persona import PersonaService
from app.services.persona_builder import PersonaBuilderService, run_draft_generation

router = APIRouter(prefix="/personas", tags=["personas"])


def get_persona_service(session: Annotated[Session, Depends(get_session)]) -> PersonaService:
    return PersonaService(session)


def get_builder_service(
    session: Annotated[Session, Depends(get_session)],
) -> PersonaBuilderService:
    return PersonaBuilderService(session)


Service = Annotated[PersonaService, Depends(get_persona_service)]
Builder = Annotated[PersonaBuilderService, Depends(get_builder_service)]
Paging = Annotated[PageParams, Query()]


@router.get("")
def list_personas(service: Service, page: Paging) -> Page[PersonaRead]:
    return service.list_personas(page.limit, page.offset)


@router.post("", status_code=status.HTTP_201_CREATED)
def create_persona(service: Service, payload: PersonaCreate) -> PersonaRead:
    return service.create_persona(payload)


@router.get("/{persona_id}")
def get_persona(service: Service, persona_id: str) -> PersonaRead:
    return service.get_persona(persona_id)


@router.patch("/{persona_id}")
def update_persona(service: Service, persona_id: str, payload: PersonaUpdate) -> PersonaRead:
    return service.update_persona(persona_id, payload)


@router.delete("/{persona_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_persona(service: Service, persona_id: str) -> None:
    service.delete_persona(persona_id)


@router.get("/{persona_id}/draft")
def get_draft(service: Service, persona_id: str) -> VersionRead:
    return service.get_draft(persona_id)


@router.patch("/{persona_id}/draft")
def update_draft(service: Service, persona_id: str, payload: DraftUpdate) -> VersionRead:
    return service.update_draft(persona_id, payload)


@router.post("/{persona_id}/draft/generate", status_code=status.HTTP_202_ACCEPTED)
def generate_draft(
    builder: Builder,
    persona_id: str,
    background_tasks: BackgroundTasks,
    overwrite: Annotated[bool, Query()] = False,
) -> PersonaRead:
    """Auto-draft from the ready documents. Poll GET /personas/{id} until `draft_status`
    leaves `running`. A draft with content is only replaced with overwrite=true."""
    persona = builder.start(persona_id, overwrite)
    background_tasks.add_task(run_draft_generation, persona_id)
    return persona


@router.get("/{persona_id}/issues")
def list_issues(
    builder: Builder,
    persona_id: str,
    page: Paging,
    issue_status: Annotated[IssueStatusFilter | None, Query(alias="status")] = None,
) -> Page[IssueRead]:
    """Conflicts first, then gaps, then vague points."""
    return builder.list_issues(persona_id, issue_status, page.limit, page.offset)


@router.post("/{persona_id}/publish")
def publish(service: Service, persona_id: str) -> VersionRead:
    return service.publish(persona_id)


@router.get("/{persona_id}/versions")
def list_versions(service: Service, persona_id: str, page: Paging) -> Page[VersionSummary]:
    return service.list_versions(persona_id, page.limit, page.offset)


@router.post("/{persona_id}/versions/{version_id}/rollback")
def rollback(service: Service, persona_id: str, version_id: str) -> VersionRead:
    return service.rollback(persona_id, version_id)
