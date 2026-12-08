from fastapi import APIRouter, Response, status

from app import __version__
from app.core.config import get_settings
from app.db.session import database_is_reachable
from app.rag.vector_store import get_vector_store
from app.schemas.health import HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
def health(response: Response) -> HealthResponse:
    """Liveness + dependency check. 503 when a dependency is down so monitors can alert."""
    checks = {
        "database": "ok" if database_is_reachable() else "error",
        "vector_store": "ok" if get_vector_store().is_healthy() else "error",
    }
    healthy = all(result == "ok" for result in checks.values())
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    settings = get_settings()
    return HealthResponse(
        status="ok" if healthy else "degraded",
        version=__version__,
        environment=settings.environment,
        checks=checks,
        features={"interview": settings.interview_enabled},
    )
