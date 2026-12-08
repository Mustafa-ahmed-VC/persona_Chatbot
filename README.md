# Persona Studio (POC)

A chatbot that thinks and talks like a specific person. You build its personality from that person's
documents, refine it through an auto-draft and interview, and chat with it. The backend is FastAPI
and the admin UI is a thin Streamlit app.

- Full plan, decisions and progress: [docs/POC_PLAN.md](docs/POC_PLAN.md)
- Step-by-step manual test of everything, with sample documents in `samples/`
  (`complete/` = no open issues, `with_issues/` = triggers every issue type):
  [docs/TESTING_GUIDE.md](docs/TESTING_GUIDE.md)
- Issues + interview can be switched off with `INTERVIEW_ENABLED=false` in `.env`.
- Current status: **Phase 5 (interview mode: resolve the auto-draft's issues)**.
  See the Progress Tracker in the plan.

## Requirements

- [uv](https://docs.astral.sh/uv/) 0.5 or newer. uv downloads Python 3.12 itself if it's missing.
- Windows, macOS or Linux.

## Setup Instructions

All commands run from the project root (`personalized_chatbot/`).

```
1. Install dependencies (creates .venv with Python 3.12, including dev tools, Streamlit,
   Qdrant client, fastembed, pypdf, python-docx, openai)
   uv sync
   → ends with "Installed N packages"

2. Configure environment
   Copy .env.example → .env
   (PowerShell: Copy-Item .env.example .env   |   bash: cp .env.example .env)
   ⚠ Set ADMIN_API_KEY (required, ≥16 chars). Generate one:
   uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
   ⚠ Set OPENAI_API_KEY for chat (https://platform.openai.com/api-keys).
     Optional: GROQ_API_KEY for the fallback (free key: https://console.groq.com/keys).
     Without any LLM key everything else works; chat answers "LLM unavailable".
   Already have a .env from an earlier phase? Copy the "Documents & vector search",
   "Chat / LLM providers" and "Auto-draft" blocks from .env.example into it (the Auto-draft
   values are also the built-in defaults, so this is optional).

3. Database migrations (creates data/app.db; run again after every pull that adds a migration)
   uv run alembic upgrade head
   → "Running upgrade 7b3c9e41d2a8 -> 9d4e6f2b1a37, auto-draft progress, warnings and
      per-part note cache"
   (The API refuses to start if this step is missing, and tells you this command.)

4. Run the tests (offline: fake embedder, fake LLM, temp Qdrant; your keys are never used)
   uv run pytest
   → all tests pass (93 passed; they ignore your .env and never call a real model)

5. Start the API (terminal 1)
   uv run uvicorn app.main:app --reload --port 8000
   → logs "app.startup"; open http://localhost:8000/api/v1/health
   → {"status":"ok",...,"checks":{"database":"ok","vector_store":"ok"}}
   → interactive API docs: http://localhost:8000/docs (click "Authorize", paste ADMIN_API_KEY)
   → logs "llm.routes chat=['openai:gpt-5-mini', 'groq:openai/gpt-oss-120b']
     builder=['openai:gpt-5-mini', 'groq:openai/gpt-oss-120b']"
     (only the providers that have a key are listed)
   ⚠ Embedded Qdrant (QDRANT_URL empty) allows ONE backend process. A second uvicorn on the
     same DATA_DIR fails at startup with "already accessed by another instance".
   ⚠ The first upload downloads the embedding model (~130 MB, needs internet) into data/models/.

6. Start the admin UI (terminal 2)
   uv run streamlit run ui/Home.py
   → opens http://localhost:8501 showing "Backend is up"
```

## Try it (Phase 1 acceptance)

1. **Personas** page → create "Me — Analyst".
2. Since Phase 4 a new persona starts from documents: upload one and **Generate draft** first
   (see Phase 4 below). Then **Open in Studio** → edit the Soul and Style → **Save & publish**
   → v1 is live.
3. Change the text or move **Directness** to 5 → **Save & publish** → v2 is live.
4. In **Version history**, click **Roll back to v1** → v1 is live again; your draft stays untouched.
5. Without the key, the API refuses: `curl http://localhost:8000/api/v1/personas` → 401.

## Try it (Phase 2 acceptance)

1. **Documents** page → pick the persona → upload a PDF, a DOCX, a TXT and an MD file.
   Each shows ⏳ queued → ⚙️ processing → 🟢 ready with a chunk count (the list refreshes itself).
2. Upload a scanned (image-only) PDF → 🔴 failed: "No extractable text (scanned PDF? …)".
3. Upload the same file again → error "This file was already uploaded as …" (409).
4. Rename a .txt to .pdf and upload it → refused as not a PDF (415).
5. Delete a document → it disappears, and its vectors and stored file are removed.

Limits: 25 MB per file (`MAX_UPLOAD_MB`), no OCR. If the API restarts while a file is
processing, that document stays "processing"; delete it and upload it again.

## Try it (Phase 3 acceptance)

1. Publish a persona with Soul + Style, upload a document or two, open **Chat**.
2. Ask something the documents cover → the answer streams in the persona's voice, with
   "Sources: file (#chunk, score)" under it.
3. Ask a follow-up → it remembers the conversation. **➕ New conversation** starts fresh; old
   ones are listed in the sidebar.
4. Studio: move **Directness** to 5 → **Save & publish** → ask the same question in a new
   conversation → visibly blunter.
5. Fallback: set `OPENAI_API_KEY` to a wrong value, restart the API, chat → still answers;
   the API log shows `llm.route_failed provider=openai` then `llm.first_token provider=groq`.
   (Needs GROQ_API_KEY.) With both keys broken → "The language model is unavailable…" and a
   **Retry** button; your question is kept.

The chat endpoint streams Server-Sent Events (`start`, `token`, `done` | `error`); see
`POST /personas/{id}/chat` in http://localhost:8000/docs.

## Try it (Phase 4 acceptance)

Needs `OPENAI_API_KEY` (or `GROQ_API_KEY`).

1. Create a persona → **Studio** says "Start from the documents" (manual editing is locked
   until the first auto-draft).
2. **Documents** → upload 3–5 essays → wait for 🟢 ready → **Generate draft**. The panel shows
   live progress ("Reading documents: 3 of 9 parts done", then "Writing the draft") and then
   "Draft ready". **Regenerate** skips straight to writing: parts already read are remembered.
3. **Studio** → Soul and Style have `## sections` whose headings the AI designed for this
   person (a skipper gets "The Nautical Decision Framework", not a fixed template). Traits are
   suggested. Good examples start with real answers taken word for word from the documents
   (marked 📄), then invented ones in situations this person faces. **Open issues** lists
   ⚔️ conflicts (with both quotes and their files), 🕳️ gaps and 🌫️ vague points.
4. While drafting runs, saving or publishing the draft is refused (409).
5. **Regenerate draft** needs the "Replace the current draft" box ticked; the live version is
   never touched. If it fails (e.g. no key), the error is shown and the old draft stays.

How it reads the documents: every page is read once in ~35-page parts (4 AI calls at a time,
by `BUILDER_MAP_MODEL`), and each part's notes are saved, so a regenerate only reads new parts.
Notes are only kept when their quote is really in the text. Three calls then write the Soul,
the Style and the examples + traits at the same time; with the interview on, one more call
lists the issues. A part that still fails after retries and fallbacks is skipped and reported
(the job fails only if more than 1 in 5 parts fail). Chat still uses the vector database. Over
`DRAFT_MAX_INPUT_TOKENS` (≈600 pages by default) generation fails fast with a clear message.
For the free Gemini setup see "FASTER FREE AUTO-DRAFT" in `.env.example`.

## Try it (Phase 5 acceptance)

1. After an auto-draft, open **Interview** (or **Resolve them in the Interview** in Studio).
   Up to 5 questions appear, conflicts first; closely related issues are asked as one
   question. **Why this is asked** shows the issue and its quotes.
2. Answer a conflict question (e.g. "both, depending on seniority"), tick **Skip** on one you
   don't want to answer, leave the rest empty → **Submit answers**.
3. The page shows each changed section **Before / After**; Studio shows the same text. The
   answered issues are resolved, the skipped one is skipped, the empty ones stay for later.
4. Give a one-word answer → you get one short follow-up question; the next answer resolves it.
5. When nothing is left: "🎉 No open issues" → review in Studio and **Save & publish**.

Each question batch and each submit is one quick AI call per affected section
(`INTERVIEW_REASONING_EFFORT=low`, about 5-10 seconds). If the draft was saved in Studio while
answers were being processed, you get "Reload the interview" and nothing is overwritten.

How versions work: every persona has exactly one **draft** (what you edit) and at most one
**published** version (what chat will use). Publish turns the draft into the next version number,
archives the old one and starts a new draft from it. Publishing needs both Soul and Style filled.
If the draft was saved in another tab since you loaded it, saving returns 409 instead of
overwriting.

## Start over (wipe all data)

Stop the API and the UI, then from the project root:

```
uv run python scripts/wipe_data.py      # type WIPE to confirm (or pass --yes)
uv run alembic upgrade head             # recreate the empty database
```

It deletes `data/app.db`, `data/uploads/`, embedded `data/qdrant/` and, when `QDRANT_URL` is
set, the `QDRANT_COLLECTION` collection on that server. The embedding model in `data/models/`
is kept.

## Project layout

```
app/core/          config, logging (request IDs), errors, middleware, API-key security
app/db/            SQLite engine + session, table models
app/api/           HTTP routers (thin)
app/schemas/       request/response models
app/services/      business logic
app/repositories/  all database access
app/rag/           parsers, chunker, embedder (fastembed), vector store (Qdrant)
app/llm/           LLM gateway (OpenAI-compatible providers, retries, fallback)
ui/                Streamlit admin UI; talks to the API only via ui/api_client.py
migrations/        Alembic migrations
tests/         pytest
docs/          master plan
data/          runtime data (gitignored): app.db, qdrant/, uploads/, models/
```

## Conventions

- Every error response has the same shape:
  `{"success": false, "error": {"code": "...", "message": "...", "details": []}}`
- Every response includes an `X-Request-ID` header, and every log line for that request includes
  the same ID.
- Lint and format: `uv run ruff check . && uv run ruff format .`
