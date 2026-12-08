from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import Depends, FastAPI

from app import __version__
from app.api.routers import chat, documents, health, interview, personas
from app.core.config import get_settings
from app.core.errors import VectorStoreUnavailableError, register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.core.security import require_api_key
from app.db.session import assert_schema_is_current, get_engine
from app.llm.gateway import get_llm_gateway
from app.rag.vector_store import get_vector_store
from app.services.persona_builder import recover_interrupted_drafts

API_PREFIX = "/api/v1"

log = structlog.get_logger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    log.info(
        "app.startup",
        version=__version__,
        environment=settings.environment,
        data_dir=str(settings.data_dir),
    )
    assert_schema_is_current()
    recover_interrupted_drafts()
    # Fails fast on an unknown EMBEDDING_MODEL, a vector-size mismatch or a locked
    # embedded store. An unreachable Qdrant server is tolerated: /health reports it.
    vector_store = get_vector_store()
    try:
        vector_store.ensure_collection()
    except VectorStoreUnavailableError:
        log.warning("vector_store.unavailable_at_startup")
    get_llm_gateway()  # logs the chat routes, or a warning when no LLM key is set
    yield
    vector_store.close()  # releases the embedded-mode folder lock (matters for --reload)
    get_vector_store.cache_clear()
    get_engine().dispose()
    log.info("app.shutdown")


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings)

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
    )
    app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(app)
    app.include_router(health.router, prefix=API_PREFIX)  # public
    for router in (personas.router, documents.router, interview.router, chat.router):
        app.include_router(router, prefix=API_PREFIX, dependencies=[Depends(require_api_key)])
    return app


app = create_app()
