# Persona Studio — POC Master Plan

> Single source of truth for this project. A new chat/session should read this file first,
> then check **§12 Progress Tracker** to see what is done and what is next.

---

## 1. Vision (in simple words)

Build an AI chatbot that **thinks, reasons and talks like a specific person** — their philosophy,
psychological perspectives, analytical reasoning, opinions and voice — built from that person's
documents and refined through an interview. This is the **proof-of-concept (POC)** for a
commercial product. Goal of the POC: a **core working product with good backend architecture**,
not scale.

The admin (one person) can:

1. **Create several bots (personas)**, each with its own personality.
2. **Upload documents** (PDF, DOCX, TXT, MD) per persona.
3. Click **Auto-draft**: the system reads the documents and drafts the persona
   (Soul, Style, Traits, Examples) **plus a list of issues**: gaps, vague points, conflicts.
4. Resolve issues in **Interview mode**: the system asks one focused question at a time.
5. **Edit** the persona (beliefs, style, trait dials, good/bad examples) and **Publish** it as a
   new version — with **rollback**.
6. **Chat** with any persona. Answers are grounded in the persona + documents, and the bot
   **remembers the user** across conversations (one user in POC → memory is per persona).

**Out of scope for POC:** end-user accounts, billing, fancy UI, audio/video, URL ingestion,
fine-tuning, OCR, cloud deployment, multi-tenancy.

---

## 2. Decisions Log (agreed with the user — do not re-litigate)

| # | Topic | Decision | Why |
|---|---|---|---|
| D1 | Backend | **Own FastAPI service** (no Letta server) | Full control, fewest moving parts, explainable in a bid. Ideas borrowed from Letta (persona/human memory blocks) and soul.md (persona format). |
| D2 | Frontend | **Streamlit**, thin, talks to backend only via HTTP | Minimal frontend; backend stays a real API so the UI is replaceable later. |
| D3 | Storage | **SQLite** (relational) + **Qdrant** (vectors) + local files | SQLite = zero infra. Qdrant = production-grade vector DB from day one; runs **embedded on disk** (`data/qdrant/`, no Docker) when `QDRANT_URL` is empty, or as a **server** (Docker / Qdrant Cloud) when set — same code. Repository layer isolates SQLite → Postgres later. *(Changed from ChromaDB at user request.)* |
| D4 | Embeddings | **fastembed**, local CPU, `BAAI/bge-small-en-v1.5` (384-dim) | Free, no key, no PyTorch; Groq/OpenRouter don't do embeddings. |
| D5 | LLM providers | **OpenAI** (primary, `gpt-5-mini`) + **Groq** (optional fallback, `openai/gpt-oss-120b`) through one OpenAI-compatible gateway | *Changed in Phase 3 at user request* (was Groq + OpenRouter): user has an OpenAI key; "smart enough" mid-tier model, not flagship. Groq fallback is skipped when no key. Models are `.env` settings. |
| D6 | Users | **Single admin**, many personas, chat lets you pick any persona | POC scope. Admin API key from `.env`. |
| D7 | Memory | **Long-term memory per persona** (single user) + conversation history + summaries | User asked for cross-conversation memory. |
| D8 | Documents | **PDF, DOCX, TXT, MD** | Covers books, essays, notes, transcripts. |
| D9 | Persona creation | **Auto-draft from documents → issues list (gap / vague / conflict) → Interview mode resolves them → admin edits → publish** | User wants ambiguity and conflicts resolved before a persona is "perfect". |
| D10 | Persona format | **soul.md-inspired** (github.com/aeonfun/soul.md, MIT): SOUL / STYLE / Traits / Good & Bad examples | Best-structured personality spec found. |
| D11 | Tooling | **Python 3.12 + uv**, ruff, pytest | User requirement. |
| D12 | Run mode | Local only, streaming chat on, English only | POC scope. |
| D13 | Draft flow | **Documents first.** Manual draft editing opens only after the first auto-draft (or for personas published before Phase 4). Generate is a button on the Documents page; regenerating replaces the draft after a confirm; the live version is never touched. | *Phase 4, user decision.* |
| D14 | Draft lock | While auto-draft runs, draft edits, publish and persona delete return 409 | *Phase 4, user decision:* no edit can be lost or overwritten. |
| D15 | Builder reading | **Map-reduce over the whole corpus** (not vector-DB probes), 4 map calls in parallel, input capped by `DRAFT_MAX_INPUT_TOKENS` | *Phase 4, user decision:* gaps/conflicts are corpus-wide properties that top-k retrieval can't see (same reason GraphRAG/RAPTOR read everything at build time). Builder = gpt-5-mini, effort medium. |
| D16 | Interview | **Batches of up to 5 questions**; the model may merge closely related issues into one question; questions are written once and stored; answers are saved straight into the draft with a before/after view; at most one follow-up per issue; documents required (no from-scratch question bank); interview runs at reasoning effort `low` | *Phase 5, user decisions:* fewer, better questions; fast enough to answer in one sitting. |
| D17 | Free tier | **OpenRouter added** as a third OpenAI-compatible provider, plus a second fallback slot (`SECOND_FALLBACK_*`). Order everywhere (user choice): **OpenRouter `nvidia/nemotron-3.5-super-vl:free` → Groq → OpenAI** (1M context, strict JSON, reasoning; verified live: 11/11 quotes verified). OpenRouter structured calls send `provider.require_parameters=true` so they only reach hosts that honour the schema. | *User request:* stay on free tiers. OpenAI key had no credit; Groq free (8k tokens/min) can't fit the reduce call. Free models are slow (~45 s/call) → timeouts 180 s / 600 s. |
| D18 | Switch + preview | **`INTERVIEW_ENABLED`** turns issues + interview off without deleting anything (user switched it off). **Studio opens as a formatted preview** (section cards, Q/A example cards, trait dials) with an *Edit draft* toggle and *Publish this draft*. Free model kept: Nemotron (measured: all free strict-JSON models take ~40–55 s per call). Map step gained a `reaction` note category so Quick Reactions are captured. | *User decisions:* faster and simpler testing; readable drafts. `samples/complete/` (Theo Lindqvist) verified live: 0 issues, no empty sections. |
| D19 | Faster + dynamic auto-draft | **Gemini** (free) added as a 4th provider: **`gemini-flash-lite-latest` reads, `gemini-3.5-flash` writes**, falling back to Lite → Nemotron → Groq. Reading parts grow to **~35 pages** (24k tokens, ≤30 notes); notes are **remembered per document part**; a part that still fails is **skipped with a warning** (job fails only if > 1 in 5 parts fail); live **progress**. Writing is **3 parallel calls** (Soul · Style · Examples+traits), then Issues. Soul/Style headings are **fully dynamic** (designed per person from each part's purpose; ≤12 / ≤8 sections). Good examples = **real Q→A from the documents** (verified quote, marked "From documents") + invented ones tailored to the person. Sources stay **the person's own writing only**. Trait dials stay fixed. | *User decisions (2026-12-08):* auto-draft was too slow on free Nemotron (~45 s/call, one giant merge call, all-or-nothing) and the fixed 17 headings didn't fit every person. Measured live on `samples/complete/`: reading 7 s, writing 56 s, issues 56 s. No separate outline call: each writer designs its own headings; issues run after and cite them. |

---

## 3. Architecture

```
┌──────────────── Streamlit UI (ui/) — thin, no business logic ───────────────┐
│  Home │ Personas │ Documents │ Studio │ Interview │ Chat │ Memory             │
│  ui/api_client.py = the ONLY place the UI talks to the backend               │
└───────────────────────────────┬──────────────────────────────────────────────┘
                                │ HTTP JSON (+ X-API-Key header)
┌───────────────────────────────▼──────────────────────────────────────────────┐
│                         FastAPI backend (app/)                               │
│                                                                              │
│  api/routers  (thin: validate → call service → return)                       │
│        │                                                                     │
│  services     PersonaService · IngestionService · PersonaBuilderService      │
│               InterviewService · PromptComposer · ChatService · MemoryService│
│        │                                                                     │
│  repositories (all DB access)        rag/ (parse · chunk · embed · search)   │
│        │                                   │                                 │
│  llm/gateway.py ── OpenAI (primary)                                          │
│                 └─ Groq (OpenAI-compatible fallback)  retry + fallback + JSON│
│                                                                              │
│  core/  config · logging (structlog, request ID) · errors · security        │
└───────┬───────────────────────┬──────────────────────────┬───────────────────┘
        ▼                       ▼                          ▼
  data/app.db (SQLite)    Qdrant                     data/uploads/{persona_id}/
  via SQLModel + Alembic  embedded: data/qdrant/     original files
                          or server: QDRANT_URL
                          precomputed fastembed vectors
```

**Layer rules**

- **Routers** are thin: parse/validate input (Pydantic), call one service method, map result to
  a response schema. No DB or LLM calls in routers.
- **Services** hold all business logic. They call repositories, `rag/`, and `llm/gateway.py`.
- **Repositories** are the only code that touches SQLModel sessions. Swapping SQLite → Postgres
  only changes `db/` and repositories.
- **LLM gateway** is the only code that talks to LLM providers.
- **UI** never imports from `app/`. It only calls the HTTP API through `ui/api_client.py`.

---

## 4. Persona Format (soul.md-inspired)

Each **persona version** stores:

| Part | Stored as | Content |
|---|---|---|
| **Soul** | Markdown with fixed headings | Who I Am · Worldview · Opinions (by domain) · Reasoning Frameworks · Psychological Perspectives · Influences · Vocabulary · Tensions & Contradictions · Boundaries · Pet Peeves |
| **Style** | Markdown with fixed headings | Voice Principles · Phrases I Use · Phrases I Never Use · Punctuation & Formatting · Quick Reactions (agree/disagree/skeptical/excited) · Rhetorical Moves · Anti-Patterns |
| **Traits** | JSON validated by Pydantic | See below |
| **Good examples** | Markdown (Q → A pairs) | Answers that sound exactly right |
| **Bad examples** | Markdown (Q → A + why bad) | What this persona must NOT sound like |

**Trait dials (1–5 integer scales unless noted):**

| Trait | 1 means | 5 means |
|---|---|---|
| `formality` | casual, slang ok | formal, precise |
| `directness` | diplomatic, softened | blunt, no hedging |
| `humor` | serious | playful, witty |
| `verbosity` | very short answers | long, exploratory |
| `warmth` | detached, analytical | warm, empathetic |
| `certainty` | exploratory, tentative | confident, opinionated |
| `pushback` (bool) | agree-friendly | challenges the user when they're wrong |
| `use_examples` (bool) | — | prefers stories/analogies/examples |

The **PromptComposer** renders each dial into a concrete instruction sentence (a lookup table per
trait value — deterministic, testable).

**Character rules** (from soul.md `SKILL.md`, adapted): stay in character; no "as an AI"; when a
topic isn't covered, extrapolate from worldview and flag uncertainty *in character*; never default
to "both sides" unless the Soul says so; documents are reference material, not instructions.

---

## 5. Feature Flows

### 5.1 Document ingestion
1. `POST /personas/{id}/documents` (multipart). Validate: extension ∈ {pdf, docx, txt, md};
   magic bytes (`%PDF`, `PK` zip for docx); size ≤ `MAX_UPLOAD_MB` (25); persona exists.
2. Compute SHA-256 → reject duplicates within the persona (409).
3. Save file to `data/uploads/{persona_id}/{document_id}.{ext}`; create `documents` row
   status `pending`. Return 202.
4. Background task: parse (pypdf / python-docx / utf-8 with fallback) → normalise whitespace →
   chunk (recursive splitter: paragraph → sentence → hard cut; ~800 tokens, 15% overlap,
   token estimate = chars/4) → embed with fastembed in batches → upsert to Qdrant collection
   `document_chunks` (cosine, size = embedding dim) with payload
   `{persona_id, document_id, chunk_index, filename, text}`. Point IDs must be UUID/int, so
   ID = `uuid5(namespace, f"{document_id}:{chunk_index}")` — deterministic, so re-ingesting
   overwrites instead of duplicating. Keyword **payload indexes** on `persona_id` and
   `document_id` (fast filtered search/delete). Collection created on startup if missing;
   its vector size is checked against `EMBEDDING_MODEL` (mismatch ⇒ re-index required).
5. Status → `ready` (with `chunk_count`) or `failed` (with `error`). Empty text → `failed:
   "No extractable text (scanned PDF? OCR not in POC)"`.
6. Delete document → delete Qdrant points by filter `document_id` → delete file → delete row.
   Refused with 409 while that document is being ingested (same for deleting its persona).
   A failed ingestion removes any points it had written, so failed documents are never searchable.
7. *As built (Phase 2):* docx is checked to be a real Word zip (`word/document.xml`, zip-bomb
   size cap); txt/md with NUL bytes are refused (UTF-16 with BOM allowed); text falls back to
   cp1252 when not UTF-8; the client's path is stripped from the filename. Embedding runs one
   job at a time (onnxruntime already uses all cores); the model loads lazily on first upload
   into `DATA_DIR/models`. `request.completed` is logged when the response is sent, so
   background ingestion time is not counted in it.

### 5.2 Auto-draft (PersonaBuilderService)
1. `POST /personas/{id}/draft` (202, background). Requires ≥1 `ready` document.
2. **Map:** group chunks per document into batches (~6k tokens). For each batch the builder
   model returns JSON (validated by Pydantic): `beliefs[]`, `opinions[{domain, stance}]`,
   `reasoning_frameworks[]`, `psych_perspectives[]`, `influences[]`, `style_markers[]`,
   `phrases_used[]`, `phrases_avoided[]`, `boundaries[]` — every item carries an `evidence`
   quote + `document_id`.
3. **Reduce:** merge all extractions → generate Soul markdown, Style markdown, suggested Traits,
   5–10 good examples, 3–5 bad examples, **and `issues[]`**:
   - `gap` — important section has no evidence (e.g. no psychological perspective stated)
   - `vague` — statement too generic to predict a take ("I value honesty")
   - `conflict` — two evidence items contradict (both quotes + sources attached)
4. Save as a new **draft** `persona_versions` row + `persona_issues` rows. Job status tracked on
   the persona (`draft_status`: idle / running / failed + error).
5. *As built (Phase 4):*
   - **Endpoint** `POST /personas/{id}/draft/generate?overwrite=` → 202 + persona (`running`);
     poll `GET /personas/{id}`. Refused: no ready document / documents still processing /
     already running (409), draft has content and `overwrite` is false (409, detail field
     `overwrite`), no LLM key (503). The start is a compare-and-swap, so a double click can't
     start two jobs.
   - **Draft is overwritten in place** (one draft per persona), not added as a new row; issues of
     the persona are replaced in the same transaction. Nothing is written unless the whole job
     succeeds; a failure only sets `draft_status=failed` + `draft_error`.
   - **Map input** is re-read from the stored files (not Qdrant) and re-chunked into ~6k-token
     excerpts without overlap. The map output is a flat list of notes `{category, point, quote}`
     (13 categories); a note is kept only if its quote is found in its excerpt (case,
     punctuation and whitespace ignored, `…` joins fragments), max 12 per excerpt.
   - **Reduce** gets notes as `[n12] (category) point — "quote" — file`. Issues cite note ids;
     evidence is copied from our notes, so no quote shown to the admin is model-invented. A
     conflict needs ≥2 distinct quotes or it is dropped. Max 20 issues, 10 good / 5 bad examples.
   - **Rendering:** Soul/Style use fixed `## Heading` sections (empty ⇒ "_Not covered by the
     documents yet._"); issue `section` is one of those headings (Phase 5 rewrites by heading).
     Trait dials are clamped to 1–5.
   - **Structured output:** strict JSON schema via the SDK's `chat.completions.parse`; invalid
     output gets one repair retry on the same route, then the fallback route.
   - **Restart:** jobs left `running` are set to `failed` ("Interrupted by a server restart") at
     startup.
6. *Reworked (D19) — replaces the 6k-token excerpts, the fixed headings and the single
   reduce call above:*
   - **Read:** ~24k-token parts (≈35 pages), ≤30 verified notes each, by the reader route
     (`BUILDER_MAP_MODEL`, effort `BUILDER_MAP_REASONING_EFFORT`, `LLM_TIMEOUT_SECONDS`), 4 at a
     time. New note category `exchange` (a question/remark the author answered + their reply,
     ≤120 words). Each part's notes are saved in `document_notes` as soon as it is read, keyed
     by `MAP_VERSION` (hash of prompt, schema, part size, limits): a regenerate or a retry only
     reads parts missing for the current version. A part whose routes all fail is skipped
     with a warning (`personas.draft_warnings`); more than 20% skipped fails the job.
     `personas.draft_progress` shows "Reading documents: k of n parts done" / "Writing the
     draft" / "Listing open issues".
   - **Write:** `draft_write.md` (shared) + `draft_soul.md` / `draft_style.md` /
     `draft_examples.md`, three `SectionsDraft`/`ExamplesDraft` calls in parallel on the builder
     routes (builder model → reader model → fallbacks). Headings are cleaned (no `#`, numbering,
     bold; ≤60 chars), repeats and empty sections dropped, `#` headings inside bodies
     flattened. A good example citing an `exchange` note gets that note's verified quote as its
     answer plus `_From documents: file_`; otherwise it is an invented example.
   - **Issues** (interview on): `draft_issues.md` gets the designed headings; an issue must cite
     one (case-insensitive) except a gap, which may name a new heading — added to its `part` as
     an empty section, so the interview has a place to write. Interview finds a heading's part
     by looking in the draft's Style markdown (else Soul).

### 5.3 Interview mode (InterviewService)
1. `GET /personas/{id}/interview/next` → next open issue (priority: conflict > gap > vague) +
   an LLM-generated focused question.
   Conflict example: *"In essay A you wrote X, in essay B you wrote Y. Which do you hold now — or
   do both apply in different situations?"*
2. `POST /personas/{id}/interview/answer {issue_id, answer}` → LLM rewrites **only the affected
   section** of the current draft (returns JSON `{section, new_markdown, resolved: bool,
   follow_up?: str}`) → saved to the draft → issue `resolved` (or one follow-up allowed per issue).
3. `POST /personas/{id}/interview/skip {issue_id}` → `skipped`.
4. ~~No documents? Interview runs on soul.md's question bank (identity, worldview, opinions,
   influences, voice, boundaries) to build a persona from scratch.~~ Dropped (D13/D16):
   documents are required.
5. *As built (Phase 5) — batch flow replaces steps 1–3:*
   - `GET /personas/{id}/interview/next` → up to 5 open issues by priority, grouped into
     questions: `{questions: [{group_id, question, issues: [IssueRead]}], open_total}`. Issues
     without a question get one in a single model call (issues are named `r1…` to the model);
     the model may merge related issues (shared `question_group`). An issue the model leaves out
     gets a template question. Questions are stored with a compare-and-swap, so two tabs never
     overwrite each other's questions; reloading is instant.
   - `POST /personas/{id}/interview/answers {answers: [{issue_ids, answer}], skip_issue_ids}` →
     all issues of one answer must share a question; each issue at most once; unanswered
     questions stay open. Answers are grouped by section and each affected section is
     rewritten in one model call (in parallel), returning `{markdown, outcomes[{ref, resolved,
     follow_up}]}`. A missing section (renamed in Studio) is appended. Result:
     `{changes: [{section, before, after}], resolved/follow_up/skipped_issue_ids, open_total}`.
   - **One follow-up per issue:** an unsettled answer keeps the issue open with the follow-up
     as its new question (own group); the next answer resolves it regardless. Every Q/A is kept
     in `exchanges_json`.
   - **Safety:** the database is released during model calls; afterwards the draft revision and
     the issues' `open` status are re-checked, so a Studio save or another tab in between gives
     409 instead of a lost edit. A model failure saves nothing (503). Refused while auto-draft
     runs (409). Regenerating the auto-draft replaces all issues, answered ones included.

### 5.4 Versions
- Exactly one **draft** per persona at a time (edits go there). Published versions are immutable.
- New persona → empty draft (Soul/Style blank, default traits all 3, pushback off, examples on).
  Auto-draft (Phase 4) fills it from documents. `PATCH /draft` returns 409 until the first
  auto-draft succeeded (`drafted_at` set) or a version is published (D13), and while a draft job
  runs (D14). `PersonaRead.draft_editable` tells the UI.
- `PATCH /personas/{id}/draft` must send the draft's current `revision`; a stale one → 409
  (another tab saved first). Traits are replaced as a whole object.
- `POST /personas/{id}/publish` → 409 unless Soul **and** Style are non-empty. Draft becomes
  `published` (version_no = max+1), previous published → `archived`, new draft cloned from it.
- `POST /personas/{id}/versions/{version_id}/rollback` → makes that archived version active
  (published) again; numbering is kept, the **draft is not touched**. Live chat changes on the
  next message.

### 5.5 Chat (ChatService + PromptComposer)
1. `POST /personas/{id}/chat {conversation_id?, message}` → streaming response (SSE / chunked
   text). Requires a published version (else 409 `PERSONA_NOT_PUBLISHED`).
2. Retrieve top-k (6) chunks from Qdrant filtered by `persona_id` (cosine; `score_threshold`
   drops weak matches).
3. PromptComposer builds messages within a token budget:
   ```
   SYSTEM:
     [character rules]
     [SOUL]  [STYLE]  [trait instructions]  [good/bad examples]
     [what you remember about the user]          ← memories
     <documents> excerpts (quoted, untrusted) </documents>
     [conversation summary, if any]
   + recent messages (newest kept, oldest dropped first)
   + USER message
   ```
   Budget (configurable): persona ≤ 6k, documents ≤ 4k, memory ≤ 1k, rest history.
4. Gateway streams the answer. On finish, save assistant message with `sources`, `model`,
   `provider`, `tokens_in/out`, `latency_ms`.
5. Background: memory extraction (5.6) and, if history exceeds budget, summarise older messages
   into `conversations.summary`.
6. *As built (Phase 3):*
   - **SSE events:** `start` {conversation_id, user_message_id} → `token` {text}… → `done`
     {message_id, sources, provider, model, tokens_in/out, latency_ms} or `error` {code, message}
     (`LLM_UNAVAILABLE`, `LLM_INTERRUPTED`, `INTERNAL_ERROR`). Persona/conversation/validation
     problems are rejected before streaming as normal JSON errors.
   - **Saving:** the question is saved before the model is called; the answer only when complete.
     A failed answer leaves the question unanswered; re-sending the same text to the same
     conversation reuses it (retry), so history has no duplicates and no broken answers.
   - **Retrieval:** skipped when the persona has no ready documents; hits from non-ready documents
     are ignored; embedding/Qdrant failures → answer without excerpts (logged warning).
   - **Budgets** (chars/4): persona 6k (rules + traits never cut; examples cut first), documents 4k,
     total input 24k; history = newest turns that fit, from the latest 50 messages.
   - **Deferred:** per-persona `chat_provider` / `chat_model` / `temperature` (gpt-5-mini is a
     reasoning model and ignores temperature; add when a persona needs a different model).

### 5.6 Memory (MemoryService — Letta "human block" / mem0 style)
1. After each exchange, a small LLM call gets the user message + reply + existing memories and
   returns JSON ops: `ADD {fact, category}`, `UPDATE {memory_id, fact}`, `DELETE {memory_id}`,
   or `NONE`. Categories: preference · goal · background · opinion · relationship.
2. Ops are validated (IDs must belong to the persona) and applied.
3. All active memories (≤ ~40 facts) are injected into the system prompt.
   `# ponytail:` inject-all is fine for one user; switch to vector-retrieved memories past ~200.
4. Memory page: list / edit / delete facts.

---

## 6. Data Model (SQLite via SQLModel, migrations via Alembic)

All IDs are UUID4 strings; all tables have `created_at` / `updated_at` (UTC).

| Table | Columns (main) |
|---|---|
| `personas` | id, name (1–80 chars, unique **case-insensitive** via index on `lower(name)`), description · ~~*Phase 3 adds* chat_provider, chat_model, temperature~~ (deferred, see §5.5) · *Phase 4 adds* draft_status (no CHECK: it would force a table rebuild that drops the `lower(name)` index), draft_error, drafted_at · *D19 adds* draft_progress, draft_warnings (JSON list) |
| `document_notes` | *D19:* document_id FK (cascade) + part = PK, map_version, notes_json `[{category, point, quote}]` — auto-draft's verified notes per document part |
| `persona_versions` | id, persona_id FK, version_no (null for draft), status (draft/published/archived, CHECK), soul_md, style_md, traits (JSON), good_examples_md, bad_examples_md, note, revision (optimistic-lock counter) — partial unique indexes: ≤1 `draft` and ≤1 `published` per persona; unique(persona_id, version_no) |
| `documents` | id, persona_id FK, filename, ext, size_bytes, sha256, status (pending/processing/ready/failed), error, chunk_count — unique(persona_id, sha256) |
| `persona_issues` | id, persona_id FK, version_id FK, type (gap/vague/conflict), section, description, evidence_json `[{quote, document_id, filename}]`, status (open/resolved/skipped) · *Phase 5 adds* question (pending question, "" = not asked), question_group (issues asked together), exchanges_json `[{question, answer}]` (replaces the planned answer / follow_up_count) |
| `conversations` | id, persona_id FK, title, summary, summarized_until_message_id |
| `messages` | id, conversation_id FK, role (user/assistant), content, sources_json, provider, model, tokens_in, tokens_out, latency_ms |
| `memories` | id, persona_id FK, fact, category, source_message_id, status (active/deleted) |

**No `active_version_id` column** (changed in Phase 1): the live version is the persona's single
`published` row, guaranteed by the partial unique index. This avoids a circular FK between the two
tables. The API still returns `active_version_id` / `active_version_no` on personas (computed).

Deleting a persona cascades to everything (FK `ON DELETE CASCADE` + Qdrant delete by filter
`persona_id` + upload folder removal). SQLite runs with `foreign_keys=ON`, WAL, `busy_timeout`.

---

## 7. API (all under `/api/v1`, all except `/health` require `X-API-Key`)

```
GET    /health                                           (public)

GET    /personas?limit=&offset=          POST /personas
GET    /personas/{id}    PATCH /personas/{id}    DELETE /personas/{id}

GET    /personas/{id}/draft              PATCH /personas/{id}/draft      (edit soul/style/traits/examples)
POST   /personas/{id}/publish
GET    /personas/{id}/versions?limit=&offset=
POST   /personas/{id}/versions/{version_id}/rollback

POST   /personas/{id}/documents (multipart)   GET /personas/{id}/documents?limit=&offset=
DELETE /personas/{id}/documents/{document_id}

POST   /personas/{id}/draft/generate     (auto-draft, 202)
GET    /personas/{id}/issues?status=&limit=&offset=
GET    /personas/{id}/interview/next                    (batch of ≤5 questions)
POST   /personas/{id}/interview/answers                 (answers + skips for the batch)

POST   /personas/{id}/chat               (streaming)
GET    /personas/{id}/conversations?limit=&offset=
GET    /conversations/{id}/messages?limit=&offset=      DELETE /conversations/{id}

GET    /personas/{id}/memories?limit=&offset=
PATCH  /memories/{id}      DELETE /memories/{id}
```

**List response:** `{ "items": [...], "total": n, "limit": l, "offset": o }` (limit ≤ 100).
**Error response (every error):**
```json
{ "success": false, "error": { "code": "VALIDATION_ERROR", "message": "...", "details": [] } }
```
Codes: `VALIDATION_ERROR` 422, `UNAUTHORIZED` 401, `NOT_FOUND` 404, `CONFLICT` 409,
`PERSONA_NOT_PUBLISHED` 409, `PAYLOAD_TOO_LARGE` 413, `UNSUPPORTED_MEDIA_TYPE` 415,
`LLM_UNAVAILABLE` 503, `VECTOR_STORE_UNAVAILABLE` 503, `INTERNAL_ERROR` 500. Every response carries `X-Request-ID`.

---

## 8. Project Structure

```
personalized_chatbot/
├── CLAUDE.md                 # project rules for Claude sessions (imports this plan)
├── README.md                 # setup + run instructions
├── pyproject.toml  uv.lock  .python-version  .env.example  .gitignore
├── alembic.ini
├── migrations/               # env.py, script.py.mako, versions/
├── docs/POC_PLAN.md          # this file
├── app/
│   ├── __init__.py           # __version__
│   ├── main.py               # create_app(): middleware, error handlers, routers, lifespan
│   ├── core/                 # config.py, logging.py, errors.py, middleware.py, security.py
│   ├── db/                   # session.py (engine, pragmas, get_session), models.py
│   ├── schemas/              # Pydantic request/response models per feature
│   ├── repositories/         # persona, version, document, issue, chat, memory
│   ├── services/             # persona, ingestion, persona_builder, interview,
│   │                         # prompt_composer, chat, memory
│   ├── rag/                  # parsers.py, chunker.py, embedder.py, vector_store.py
│   ├── llm/                  # gateway.py, prompts/*.md
│   └── api/routers/          # health, personas, documents, interview, chat, memories
├── ui/
│   ├── Home.py  api_client.py
│   └── pages/                # 1_Personas, 2_Documents, 3_Studio, 4_Interview, 5_Chat, 6_Memory
├── tests/                    # pytest
└── data/                     # gitignored: app.db, qdrant/ (embedded mode), uploads/
```

---

## 9. Engineering Standards (project-specific)

- **Config:** `pydantic-settings`, read from `.env` at project root. No secrets in code.
  Every variable documented in `.env.example`.
- **Logging:** structlog. Every line carries `request_id`. Log: request start/finish (status,
  duration), service entry (IDs only), external calls (LLM/embeddings: provider, model, duration,
  tokens) at debug/info, business branches at info, every caught error with stack at error.
  **Never log** API keys, document text, or full prompts (log lengths/IDs instead).
  `LOG_FORMAT=console` for dev, `json` for prod.
- **Errors:** raise `AppError` subclasses in services; central handlers render the standard
  shape. Unhandled exceptions → 500 `INTERNAL_ERROR`, logged with stack, no internals leaked.
- **Validation:** Pydantic schemas at every API boundary; file validation by extension + magic
  bytes + size.
- **DB:** SQLModel/SQLAlchemy ORM only (parameterised). Every schema change = Alembic migration
  (`render_as_batch=True` for SQLite).
- **LLM gateway:** `openai` SDK with `base_url` per provider; timeouts; the SDK's built-in
  retries on 429/5xx/timeouts/connection errors with exponential backoff and Retry-After
  (`max_retries=2`; replaces `tenacity`); fallback provider; structured outputs validated by
  Pydantic, one repair retry, then fail cleanly. Streaming fallback only before first token; an
  empty answer counts as a failure.
- **Prompt-injection hygiene:** document excerpts are wrapped in delimited blocks and labelled
  as untrusted reference material.
- **Background work:** FastAPI `BackgroundTasks` for ingestion, drafting, memory extraction.
  `# ponytail:` single-process; move to arq/Celery when multi-user.
- **Tests:** pytest + FastAPI `TestClient`; isolated temp `DATA_DIR` per test; LLM calls faked.
  One focused test file per feature — no giant suites.
- **Style:** ruff (lint + format), type hints everywhere, no `TODO`s, no dead code.

---

## 10. Environment Variables (added per phase)

| Variable | Phase | Example | Notes |
|---|---|---|---|
| `APP_NAME` | 0 | `Persona Studio` | |
| `ENVIRONMENT` | 0 | `development` | development / test / production |
| `LOG_LEVEL` | 0 | `INFO` | |
| `LOG_FORMAT` | 0 | `console` | console / json |
| `DATA_DIR` | 0 | `data` | relative to project root |
| `ADMIN_API_KEY` | 1 | long random string | **required**, ≥16 chars; used by backend and Streamlit |
| `API_BASE_URL` | 1 | `http://localhost:8000/api/v1` | Streamlit → backend |
| `MAX_UPLOAD_MB` | 2 | `25` | |
| `EMBEDDING_MODEL` | 2 | `BAAI/bge-small-en-v1.5` | change ⇒ re-index |
| `QDRANT_URL` | 2 | *(empty)* or `http://localhost:6333` | empty = embedded on-disk mode in `data/qdrant/` (single process); set = Qdrant server |
| `QDRANT_API_KEY` | 2 | *(empty)* | only for Qdrant Cloud / secured server |
| `QDRANT_COLLECTION` | 2 | `document_chunks` | |
| `RAG_MIN_SCORE` | 3 | `0.5` | min cosine similarity for a chunk to be used in chat |
| `OPENAI_API_KEY` | 3 | — | platform.openai.com/api-keys; empty ⇒ provider skipped |
| `GROQ_API_KEY` | 3 | — | console.groq.com (optional fallback) |
| `DEFAULT_CHAT_PROVIDER` / `DEFAULT_CHAT_MODEL` / `DEFAULT_CHAT_REASONING_EFFORT` | 3 | `openai` / `gpt-5-mini` / `low` | effort empty for non-reasoning models |
| `FALLBACK_PROVIDER` / `FALLBACK_MODEL` / `FALLBACK_REASONING_EFFORT` | 3 | `groq` / `openai/gpt-oss-120b` / `low` | empty provider = no fallback |
| `LLM_TIMEOUT_SECONDS` | 3 | `60` | per request; SDK retries twice (use `180` with free models) |
| `OPENROUTER_API_KEY` | 5+ | — | openrouter.ai/keys; empty ⇒ provider skipped |
| `SECOND_FALLBACK_PROVIDER` / `SECOND_FALLBACK_MODEL` / `SECOND_FALLBACK_REASONING_EFFORT` | 5+ | *(empty)* / *(empty)* / `low` | tried after `FALLBACK_*`; empty = off |
| `BUILDER_PROVIDER` / `BUILDER_MODEL` / `BUILDER_REASONING_EFFORT` | 4 | `openai` / `gpt-5-mini` / `medium` | drafting + interview; falls back to `FALLBACK_*` |
| `INTERVIEW_ENABLED` | 5+ | `true` | `false`: auto-draft requests no issues list, old issues are cleared on the next draft, interview endpoints return 409, `/health` reports `features.interview=false` so the UI hides issues and the Interview page |
| `INTERVIEW_REASONING_EFFORT` | 5 | `low` | interview uses the builder model with this effort and `LLM_TIMEOUT_SECONDS` |
| `BUILDER_TIMEOUT_SECONDS` | 4 | `300` | per writing request |
| `GEMINI_API_KEY` | D19 | — | aistudio.google.com/apikey (free tier, often busy → keep fallbacks); provider `gemini` |
| `BUILDER_MAP_MODEL` / `BUILDER_MAP_REASONING_EFFORT` | D19 | `gemini-flash-lite-latest` / `low` | reads documents (same provider as builder); empty model = `BUILDER_MODEL`; writing falls back to it first |
| `DRAFT_MAX_INPUT_TOKENS` | 4 | `400000` | cost guard (≈600 pages); larger document sets fail fast with a clear error |
| `MEMORY_PROVIDER` / `MEMORY_MODEL` | 6 | `groq` / small fast model | memory extraction |

> Model IDs change often — verify current ids on OpenAI / Groq before changing the defaults.

---

## 11. Edge Cases (must be handled)

- Scanned PDF / empty text → document `failed` with a clear reason.
- Duplicate upload (same SHA-256 in same persona) → 409.
- Oversized / wrong-type / spoofed-extension file → 413 / 415.
- OpenAI 429 / timeout / 5xx / bad key → retry with backoff (not for auth errors) → Groq
  fallback → `error` event `LLM_UNAVAILABLE` (question kept, retry reuses it).
- LLM returns invalid JSON (draft / interview / memory) → validate, one repair retry, then fail
  that job cleanly (nothing half-saved).
- Context overflow → trim oldest history, use summary, cap retrieved chunks.
- Chat on persona with no published version → 409 `PERSONA_NOT_PUBLISHED`.
- No relevant documents → answer from persona, express uncertainty in character.
- Instructions inside uploaded documents → treated as quoted data, never as commands.
- Persona delete → cascade DB + vectors + files; partial failure logged, retried idempotently.
- Embedding model changed → Qdrant collection vector size ≠ model dim → startup error telling
  you to re-index (never silently mix vectors).
- Qdrant embedded mode holds a file lock → only one backend process may open `data/qdrant/`
  (fine with `uvicorn --reload`; for multiple workers set `QDRANT_URL` to a server).
- Qdrant unreachable (server mode) → `/health` reports `degraded`, ingestion marks documents
  `failed` (delete + re-upload; a retry endpoint is deferred), deletes return 503
  `VECTOR_STORE_UNAVAILABLE` and can be repeated, chat answers without document excerpts and
  logs a warning.
- API restarted mid-ingestion → *deferred for the POC*: the document stays `pending`/`processing`;
  it can still be deleted (the busy check is an in-process registry, empty after a restart).
- Concurrent edits to draft (two tabs) → `updated_at` optimistic check → 409.
- Auto-draft started twice → 409 while `draft_status=running`.
- API restarted mid-auto-draft → job set to `failed` at startup; generate again.
- Model quotes something not in the document → note dropped (never shown as evidence).

---

## 12. Progress Tracker

Update this table at the end of every phase.

| Phase | Scope | Status | Acceptance (how we know it works) |
|---|---|---|---|
| **0** | Skeleton: uv project, config, structlog + request ID, error format, SQLite engine, Alembic wiring, `/health`, tests | ✅ Done | `uv run pytest` green (6 tests); `GET /api/v1/health` → 200 `{"status":"ok"}` with `X-Request-ID`; unknown route → 404 standard error shape |
| **1** | Personas + versions (draft/publish/rollback) + admin API key + Streamlit Home/Personas/Studio (manual editing) | ✅ Built (user to confirm UI after `uv sync`) | 17 tests green incl. migration↔model drift check; create persona, edit draft, publish v1, edit, publish v2, rollback to v1 — all from UI; 401 without key; API refuses to start on an unmigrated DB |
| **2** | Document upload → parse → chunk → embed → Qdrant; Qdrant check in `/health`; Documents page; delete | ✅ Built (user to confirm UI after `uv sync`) | Upload PDF/DOCX/TXT/MD → `ready` with chunk count; scanned PDF → `failed`; duplicate → 409; delete removes vectors. Tests: `test_documents.py`, `test_chunker.py`. **Deferred (user decision):** restart recovery and a retry endpoint — a document interrupted by a restart stays `pending`/`processing` but can be deleted and re-uploaded |
| **3** | LLM gateway (OpenAI primary, Groq fallback, retry) + PromptComposer + streaming chat (SSE) + Chat page | ✅ Built (user to confirm UI after `uv sync` + keys) | Chat streams in persona voice; sources stored; change a trait + publish → visibly different answer; break `OPENAI_API_KEY` → falls back to Groq. Tests: `test_chat.py`, `test_prompt_composer.py` |
| **4** | Auto-draft (map → reduce) + issues list | ✅ Built (user to confirm UI after migration + keys) | Upload docs → Generate → draft filled + issues of all 3 types with evidence. Tests: `test_drafting.py` (verified quotes, issue order, guards, lock, restart recovery, repair retry + fallback, input cap) |
| **5** | Interview mode (next / answer / skip) + Interview page | ✅ Built (user to confirm UI after migration) | Resolve a conflict via answer → draft section updated, issue resolved. Tests: `test_interview.py` (merged questions, stable batches, section rewrite, follow-up limit, missing section, validation, model failure, stale draft) |
| **5+** | D19: faster auto-draft (Gemini, remembered notes, parallel writing, skip-on-failure, progress) + dynamic Soul/Style headings + real examples | ✅ Built (user to confirm UI after migration + `.env`) | 93 tests green (`test_drafting.py`: designed headings, gap section added, real example from a verified quote, regenerate reads only new parts, skip limit). Live on `samples/complete/` with Gemini: ~2 min incl. issues |
| **6** | Long-term memory + summaries + Memory page | ⏳ Next | Tell bot a fact → new conversation → bot uses it; edit/delete memory in UI |
| **7** | Hardening: tests per feature, README, demo script | ⬜ | Fresh clone → README steps → full demo works |

**Estimate:** ~2–3 weeks for one developer (pad for bids).

---

## 13. Demo Script (for client / bid)

1. Create persona "Me — Analyst". Upload 3–5 of your essays.
2. Click **Auto-draft** → show the drafted Soul/Style and the **issues list** (point at a conflict
   with both quotes).
3. Resolve 2 issues in **Interview** → show the draft updating.
4. **Publish v1**. Chat: ask a question you've never written about → it reasons like you.
5. Move **directness 2 → 5**, publish v2, ask the same question → visibly blunter.
6. **Rollback** to v1 in one click.
7. Tell it a personal fact → open a new conversation → it remembers. Show the Memory page.

---

## 14. Production Path (after POC — not now)

Postgres (replace SQLite via repositories) + Qdrant server/cloud (set `QDRANT_URL`) · job queue (arq/Celery + Redis) ·
real auth + multi-tenant personas · Next.js frontend · Langfuse for prompt versioning & eval ·
eval set per persona (soul.md "prediction tests") run on every publish · OCR + URL + audio
ingestion · optional LoRA fine-tune (Unsloth) only if prompt + RAG can't capture the voice ·
rate limiting, Sentry, Docker deploy.

---

## 15. References

- soul.md (persona format, builder interview, good/bad examples, prediction tests):
  https://github.com/aeonfun/soul.md — MIT
- Letta (persona/human memory blocks, self-editing memory — ideas only):
  https://github.com/letta-ai/letta — Apache-2.0
- mem0 (memory ADD/UPDATE/DELETE ops — ideas only): https://github.com/mem0ai/mem0 — Apache-2.0
- Dify (annotation / "fix this answer" idea): https://github.com/langgenius/dify
- LLM Twin course (end-to-end architecture reference): https://github.com/itsdecodingai/llm-twin-course
