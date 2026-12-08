from collections.abc import Iterator
from functools import lru_cache
from typing import Any

import structlog
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, create_engine

from app.core.config import PROJECT_ROOT, get_settings

log = structlog.get_logger(__name__)


def alembic_config() -> Config:
    """Alembic config without alembic.ini, so it never reconfigures our logging."""
    config = Config()
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    return config


def _apply_sqlite_pragmas(dbapi_connection: Any, _: Any) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")  # SQLite ignores FKs (and cascades) otherwise
        cursor.execute("PRAGMA journal_mode=WAL")  # readers don't block the background writer
        cursor.execute("PRAGMA busy_timeout=5000")  # wait instead of failing on a locked DB
    finally:
        cursor.close()


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        settings.database_url,
        # FastAPI runs sync endpoints in a threadpool, so connections cross threads.
        connect_args={"check_same_thread": False},
    )
    event.listen(engine, "connect", _apply_sqlite_pragmas)
    log.info("db.engine_created", database=settings.database_url)
    return engine


def get_session() -> Iterator[Session]:
    """FastAPI dependency: one session per request, always closed."""
    with Session(get_engine()) as session:
        yield session


def assert_schema_is_current() -> None:
    """Fail fast at startup instead of 500-ing on 'no such table' at the first request."""
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    with get_engine().connect() as connection:
        current = MigrationContext.configure(connection).get_current_revision()
    if current != head:
        log.error("db.schema_outdated", current_revision=current, head_revision=head)
        raise RuntimeError(
            f"Database schema is at revision {current!r}, code expects {head!r}. "
            "Run: uv run alembic upgrade head"
        )


def database_is_reachable() -> bool:
    try:
        with get_engine().connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        log.exception("db.health_check_failed")
        return False
    return True
