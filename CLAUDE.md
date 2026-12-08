# Persona Studio — Project Instructions

Personality chatbot POC: FastAPI backend + thin Streamlit UI. Admin creates personas from
documents, refines them via auto-draft + interview, and chats with them.

**Read the master plan first:** @docs/POC_PLAN.md
It holds every agreed decision (§2 — do not re-litigate), the architecture, data model, API,
and the **Progress Tracker (§12)** that says which phase is next.

## Working rules for this repo

- Work phase by phase as listed in §12. At the end of a phase: update the tracker row, add any
  new env vars to `.env.example` and §10, and add setup/run steps to `README.md`.
- Layering is strict: routers → services → repositories / rag / llm gateway. UI only talks to
  the backend through `ui/api_client.py`.
- Every schema change ships with an Alembic migration (`render_as_batch=True` for SQLite).
- Raise `AppError` subclasses (`app/core/errors.py`); never hand-build error JSON in routers.
- Get loggers with `structlog.get_logger(__name__)`. Never log secrets, document text or full
  prompts.
- Do not run `uv sync`, migrations or installs automatically — give the user the commands.
- Python layout replaces the Node layout from the global CLAUDE.md: `api/routers` = routes,
  `services`, `repositories`, `schemas` = DTOs, `core` = config/logger/errors/middleware.

## Commands (from project root)

```
uv sync                                        # install deps (incl. dev group)
uv run uvicorn app.main:app --reload --port 8000
uv run streamlit run ui/Home.py                # admin UI (needs the API running)
uv run alembic revision --autogenerate -m "msg" && uv run alembic upgrade head
uv run pytest
uv run ruff check . && uv run ruff format .
```
