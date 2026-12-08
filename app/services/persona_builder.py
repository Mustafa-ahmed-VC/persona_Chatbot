"""Auto-draft: read every ready document (map), then write the persona from the notes.

The whole corpus is read, not searched: gaps and conflicts are properties of everything the
person wrote, which top-k retrieval can't see. Every note must carry a quote that is found
verbatim in its part, and issues and real examples cite notes by id, so no evidence shown
to the admin is model-invented.

Speed and resilience:
- Notes are saved per document part as soon as it is read, so a regenerate (or a retry
  after a failure) only reads parts it hasn't read with the current prompt.
- A part that still fails after retries and fallbacks is skipped with a warning, unless
  more than MAX_SKIPPED_SHARE of the parts fail.
- Soul, Style and Examples+traits are written by three calls in parallel; the issues list
  (interview on) follows, because it must cite the headings those calls designed.
The draft and issues are only written when the whole job succeeds.
"""

import hashlib
import json
import re
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

import structlog
from pydantic import BaseModel
from sqlmodel import Session

from app.core.config import get_settings
from app.core.errors import ConflictError, LlmUnavailableError, NotFoundError
from app.db.models import (
    Document,
    DraftStatus,
    IssueType,
    PersonaIssue,
    PersonaVersion,
    VersionStatus,
    utcnow,
)
from app.db.session import get_engine
from app.llm.gateway import NO_PROVIDER_MESSAGE, get_llm_gateway
from app.rag.chunker import CHARS_PER_TOKEN, chunk_text
from app.rag.parsers import DocumentParseError, extract_text
from app.repositories.document import DocumentRepository
from app.repositories.issue import IssueRepository
from app.repositories.persona import PersonaRepository
from app.repositories.version import VersionRepository
from app.schemas.common import Page
from app.schemas.draft import (
    BadExample,
    ExamplesDraft,
    GoodExample,
    IssueRead,
    IssuesDraft,
    MapResult,
    SectionsDraft,
)
from app.schemas.persona import PersonaRead, Traits
from app.services.ingestion import document_path
from app.services.persona import DRAFT_RUNNING_MESSAGE, PersonaService
from app.services.prompt_composer import escape_delimiters

log = structlog.get_logger(__name__)

MAP_BATCH_TOKENS = 24_000  # ≈ 35 book pages per reading call
MAP_CONCURRENCY = 4
MAX_NOTES_PER_BATCH = 30
MAX_POINT_CHARS = 300
MAX_QUOTE_CHARS = 300
MAX_EXCHANGE_QUOTE_CHARS = 900  # an exchange quote is a whole reply, used as a real example
MAX_SKIPPED_SHARE = 0.2  # more unreadable parts than this fails the job
MAX_SOUL_SECTIONS = 12
MAX_STYLE_SECTIONS = 8
MAX_HEADING_CHARS = 60  # persona_issues.section holds 64
MAX_ISSUES = 20
MAX_GOOD_EXAMPLES = 10
MAX_BAD_EXAMPLES = 5
_MAX_ERROR_CHARS = 1000
_MAX_WARNING_CHARS = 300
_MAX_DESCRIPTION_CHARS = 2000
EMPTY_SECTION = "_Not covered by the documents yet._"
INTERRUPTED_ERROR = "Interrupted by a server restart. Generate the draft again."
DRAFT_FIELDS = ("soul_md", "style_md", "good_examples_md", "bad_examples_md")
EXCHANGE = "exchange"

_PROMPTS = Path(__file__).resolve().parents[1] / "llm" / "prompts"


def _prompt(name: str) -> str:
    return (_PROMPTS / f"{name}.md").read_text(encoding="utf-8")


MAP_PROMPT = _prompt("draft_map")
WRITE_PROMPT = _prompt("draft_write")
SOUL_PROMPT = WRITE_PROMPT + _prompt("draft_soul")
STYLE_PROMPT = WRITE_PROMPT + _prompt("draft_style")
EXAMPLES_PROMPT = WRITE_PROMPT + _prompt("draft_examples")
ISSUES_PROMPT = WRITE_PROMPT + _prompt("draft_issues")

# Remembered notes are reused only if they were read the same way: same prompt, schema,
# part size and limits. Change any of them and every part is read again.
MAP_VERSION = hashlib.sha256(
    json.dumps(
        [
            MAP_PROMPT,
            MapResult.model_json_schema(),
            MAP_BATCH_TOKENS,
            MAX_NOTES_PER_BATCH,
            MAX_POINT_CHARS,
            MAX_QUOTE_CHARS,
            MAX_EXCHANGE_QUOTE_CHARS,
        ]
    ).encode()
).hexdigest()[:16]

_NOT_WORD = re.compile(r"[\W_]+")
_ELLIPSIS = re.compile(r"\.{3,}|…")
_BODY_HEADING = re.compile(r"^#{1,6}[ \t]+", re.MULTILINE)
_HEADING_MARKS = re.compile(r"^[#*_\s]*(?:\d+[.)]\s+)?[*_\s]*|[*_\s]+$")  # "## 1. **X**" → "X"


class DraftJobError(Exception):
    """The job can't finish; the message is shown to the admin as draft_error."""


@dataclass(frozen=True)
class Batch:
    document_id: str
    filename: str
    part: int
    parts: int
    text: str


@dataclass(frozen=True)
class Note:
    id: str
    category: str
    point: str
    quote: str
    document_id: str
    filename: str


# ---- pure helpers -------------------------------------------------------------------------------


def _normalise(text: str) -> str:
    return _NOT_WORD.sub(" ", text.casefold()).strip()


def quote_found(quote: str, source: str) -> bool:
    """True if every ellipsis-separated part of `quote` occurs in `source`, ignoring case,
    punctuation and whitespace (models straighten quotes and fix spacing)."""
    haystack = f" {_normalise(source)} "
    parts = [_normalise(part) for part in _ELLIPSIS.split(quote)]
    parts = [part for part in parts if part]
    return bool(parts) and all(f" {part} " in haystack for part in parts)


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def clean_heading(text: str) -> str:
    """One line, without markdown marks or numbering, short enough for persona_issues."""
    return _clip(_HEADING_MARKS.sub("", " ".join(text.split())), MAX_HEADING_CHARS)


def sections_md(draft: SectionsDraft, limit: int) -> str:
    """`## Heading` sections; empty or repeated headings are dropped, headings inside a body
    are flattened (they would split the section for Studio and the interview)."""
    seen: set[str] = set()
    parts: list[str] = []
    for section in draft.sections:
        heading = clean_heading(section.heading)
        body = _BODY_HEADING.sub("", section.body).strip()
        if not heading or not body or heading.casefold() in seen:
            continue
        seen.add(heading.casefold())
        parts.append(f"## {heading}\n{body}")
        if len(parts) == limit:
            break
    return "\n\n".join(parts)


def headings_of(markdown: str) -> list[str]:
    return re.findall(r"^## +(.+?)[ \t]*$", markdown, re.MULTILINE)


def _good_md(examples: Sequence[GoodExample], notes: dict[str, Note]) -> str:
    """A real example's answer is the verified quote itself, never the model's copy of it."""
    blocks: list[str] = []
    used: set[str] = set()
    for example in examples[:MAX_GOOD_EXAMPLES]:
        question = example.question.strip()
        note = notes.get(example.note_id.strip())
        if note is not None and note.category == EXCHANGE and note.id not in used:
            used.add(note.id)
            blocks.append(
                f"**Q:** {question}\n**A:** {note.quote}\n_From documents: {note.filename}_"
            )
        elif example.answer.strip():
            blocks.append(f"**Q:** {question}\n**A:** {example.answer.strip()}")
    return "\n\n".join(blocks)


def _bad_md(examples: Sequence[BadExample]) -> str:
    return "\n\n".join(
        f"**Q:** {example.question.strip()}\n**A:** {example.answer.strip()}\n"
        f"**Why it's wrong:** {example.why_bad.strip()}"
        for example in examples[:MAX_BAD_EXAMPLES]
    )


def _traits(result: ExamplesDraft) -> dict[str, int | bool]:
    # Dials are clamped, not rejected: a 6 means "very", not "redo the whole draft".
    values = {
        name: min(5, max(1, value)) if type(value) is int else value
        for name, value in result.traits.model_dump().items()
    }
    return Traits(**values).model_dump()


def _issues(
    result: IssuesDraft,
    notes: Sequence[Note],
    markdown: dict[str, str],
    persona_id: str,
    draft_id: str,
) -> list[PersonaIssue]:
    """Issues citing known notes and headings. A gap may name a heading the draft lacks: it
    is added to its part as an empty section, so the interview has a place to write to.
    `markdown` ({"soul": ..., "style": ...}) is updated in place."""
    by_id = {note.id: note for note in notes}
    known = {
        heading.casefold(): heading for part in markdown.values() for heading in headings_of(part)
    }
    issues: list[PersonaIssue] = []
    for issue in result.issues[:MAX_ISSUES]:
        cited = [by_id[note_id] for note_id in dict.fromkeys(issue.note_ids) if note_id in by_id]
        if issue.type == IssueType.CONFLICT and len({note.quote for note in cited}) < 2:
            log.info("draft.issue_dropped", reason="conflict_without_two_sources")
            continue
        section = clean_heading(issue.section)
        if section.casefold() in known:
            section = known[section.casefold()]
        elif issue.type == IssueType.GAP and section:
            markdown[issue.part] = (
                f"{markdown[issue.part]}\n\n## {section}\n{EMPTY_SECTION}".strip()
            )
            known[section.casefold()] = section
        else:
            log.info("draft.issue_dropped", reason="unknown_section")
            continue
        issues.append(
            PersonaIssue(
                persona_id=persona_id,
                version_id=draft_id,
                type=issue.type,
                section=section,
                description=_clip(issue.description, _MAX_DESCRIPTION_CHARS),
                evidence_json=[
                    {
                        "quote": note.quote,
                        "document_id": note.document_id,
                        "filename": note.filename,
                    }
                    for note in cited
                ],
            )
        )
    return issues


def _batches(documents: Sequence[tuple[Document, str]]) -> list[Batch]:
    batches: list[Batch] = []
    for document, text in documents:
        parts = chunk_text(text, max_chars=MAP_BATCH_TOKENS * CHARS_PER_TOKEN, overlap_chars=0)
        batches += [
            Batch(document.id, document.filename, index, len(parts), part)
            for index, part in enumerate(parts, 1)
        ]
    return batches


def _map_messages(name: str, batch: Batch) -> list[dict[str, str]]:
    source = escape_delimiters(batch.filename).replace('"', "'")
    return [
        {"role": "system", "content": MAP_PROMPT},
        {
            "role": "user",
            "content": f"Author: {name}\nExcerpt {batch.part} of {batch.parts} from {source}.\n\n"
            f'<documents>\n<excerpt source="{source}">\n{escape_delimiters(batch.text)}\n'
            "</excerpt>\n</documents>",
        },
    ]


def _notes_block(notes: Sequence[Note]) -> str:
    lines = "\n".join(
        f'[{note.id}] ({note.category}) {note.point} — "{note.quote}" — {note.filename}'
        for note in notes
    )
    return f"<notes>\n{escape_delimiters(lines)}\n</notes>"


def _write_messages(system: str, name: str, body: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": f"Person: {name}\n\n{body}"},
    ]


def _part_warning(batch: Batch, reason: str) -> str:
    return _clip(
        f"Part {batch.part} of {batch.parts} of '{batch.filename}' couldn't be read: {reason}",
        _MAX_WARNING_CHARS,
    )


# ---- request-time service -----------------------------------------------------------------------


class PersonaBuilderService:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.personas = PersonaRepository(session)
        self.versions = VersionRepository(session)
        self.documents = DocumentRepository(session)
        self.issues = IssueRepository(session)

    def start(self, persona_id: str, overwrite: bool) -> PersonaRead:
        """Validate and mark the job `running`. The caller schedules run_draft_generation."""
        log.info("draft.start", persona_id=persona_id, overwrite=overwrite)
        persona = self.personas.get(persona_id)
        if persona is None:
            raise NotFoundError("Persona not found.")
        if persona.draft_status == DraftStatus.RUNNING:
            raise ConflictError(DRAFT_RUNNING_MESSAGE)
        if self.documents.has_busy(persona_id):
            raise ConflictError(
                "Some documents are still being processed. Generate once they are ready "
                "(delete any that stay stuck in processing)."
            )
        if not self.documents.has_ready(persona_id):
            raise ConflictError("Upload at least one document and wait until it is ready.")
        draft = self.versions.get_by_status(persona_id, VersionStatus.DRAFT)
        if draft is None:
            log.error("draft.missing", persona_id=persona_id)
            raise ConflictError("This persona has no draft. Its data is inconsistent.")
        if not overwrite and any(getattr(draft, field).strip() for field in DRAFT_FIELDS):
            raise ConflictError(
                "The draft already has content. Generating replaces it; confirm to continue.",
                details=[{"field": "overwrite", "message": "must be true to replace the draft"}],
            )
        gateway = get_llm_gateway()
        if not gateway.builder_routes or not gateway.reader_routes:
            raise LlmUnavailableError(NO_PROVIDER_MESSAGE)
        if not self.personas.start_drafting(persona_id):  # lost a race with a second click
            self.session.rollback()
            raise ConflictError(DRAFT_RUNNING_MESSAGE)
        self.session.commit()
        log.info("draft.queued", persona_id=persona_id)
        return PersonaService(self.session).get_persona(persona_id)

    def list_issues(
        self, persona_id: str, status: str | None, limit: int, offset: int
    ) -> Page[IssueRead]:
        if self.personas.get(persona_id) is None:
            raise NotFoundError("Persona not found.")
        items, total = self.issues.list_for_persona(persona_id, status, limit, offset)
        return Page(
            items=[IssueRead.model_validate(item) for item in items],
            total=total,
            limit=limit,
            offset=offset,
        )


# ---- background job ----------------------------------------------------------------------------


def run_draft_generation(persona_id: str) -> None:
    """Background task. Never raises: ends with draft_status `idle` (done) or `failed`."""
    started = time.perf_counter()
    log.info("draft.job_started", persona_id=persona_id)
    try:
        _generate(persona_id)
    except DraftJobError as exc:
        reason = str(exc)
    except LlmUnavailableError as exc:
        reason = exc.message
    except Exception:
        log.exception("draft.job_crashed", persona_id=persona_id)
        reason = "Unexpected error while drafting. See the server logs."
    else:
        log.info(
            "draft.job_done",
            persona_id=persona_id,
            duration_ms=round((time.perf_counter() - started) * 1000),
        )
        return
    log.info("draft.job_failed", persona_id=persona_id, reason=reason)
    try:
        with Session(get_engine()) as session:
            PersonaRepository(session).stop_drafting(
                persona_id, DraftStatus.FAILED, reason[:_MAX_ERROR_CHARS]
            )
            session.commit()
    except Exception:
        log.exception("draft.mark_failed_error", persona_id=persona_id)


def recover_interrupted_drafts() -> None:
    """At startup: jobs left `running` died with the previous process (single-process app)."""
    with Session(get_engine()) as session:
        count = PersonaRepository(session).stop_drafting(
            None, DraftStatus.FAILED, INTERRUPTED_ERROR
        )
        session.commit()
    if count:
        log.warning("draft.interrupted_jobs_reset", count=count)


def _progress(persona_id: str, text: str) -> None:
    with Session(get_engine()) as session:
        PersonaRepository(session).set_draft_progress(persona_id, text)
        session.commit()


def _generate(persona_id: str) -> None:
    # Phase 1: read inputs, then release the session: the LLM phase takes minutes.
    with Session(get_engine()) as session:
        persona = PersonaRepository(session).get(persona_id)
        if persona is None:
            log.info("draft.skipped_missing", persona_id=persona_id)
            return
        name = persona.name
        documents = DocumentRepository(session).list_ready(persona_id)
    if not documents:
        raise DraftJobError("No ready documents left. Upload documents and try again.")

    texts: list[tuple[Document, str]] = []
    for document in documents:
        try:
            texts.append((document, extract_text(document_path(document), document.ext)))
        except (DocumentParseError, OSError) as exc:
            log.warning("draft.document_unreadable", document_id=document.id)
            raise DraftJobError(f"Couldn't read '{document.filename}': {exc}") from exc
    total_tokens = sum(len(text) for _, text in texts) // CHARS_PER_TOKEN
    limit = get_settings().draft_max_input_tokens
    if total_tokens > limit:
        raise DraftJobError(
            f"The documents hold about {total_tokens:,} tokens; auto-draft reads at most "
            f"{limit:,} (DRAFT_MAX_INPUT_TOKENS). Delete some documents or raise the limit."
        )

    # Phase 2: read (map) → write, no database session held during model calls.
    notes, warnings = _read(persona_id, name, _batches(texts), total_tokens)
    _progress(persona_id, "Writing the draft")
    soul, style, examples = _write(name, notes)
    markdown = {
        "soul": sections_md(soul, MAX_SOUL_SECTIONS),
        "style": sections_md(style, MAX_STYLE_SECTIONS),
    }
    if not markdown["soul"] or not markdown["style"]:
        raise DraftJobError("The language model returned an empty Soul or Style. Try again.")
    issues = None
    if get_settings().interview_enabled:
        _progress(persona_id, "Listing open issues")
        issues = _write_issues(name, notes, markdown)

    # Phase 3: write draft + issues in one transaction.
    _save(persona_id, markdown, examples, issues, notes, warnings)


def _read(
    persona_id: str, name: str, batches: Sequence[Batch], total_tokens: int
) -> tuple[list[Note], list[str]]:
    """Verified notes of every part, in document order, and a warning per skipped part."""
    with Session(get_engine()) as session:
        cached = DocumentRepository(session).cached_notes(
            list(dict.fromkeys(batch.document_id for batch in batches)), MAP_VERSION
        )
    found: dict[int, list[dict[str, str]]] = {
        index: cached[(batch.document_id, batch.part)]
        for index, batch in enumerate(batches)
        if (batch.document_id, batch.part) in cached
    }
    todo = [index for index in range(len(batches)) if index not in found]
    log.info(
        "draft.reading",
        persona_id=persona_id,
        parts=len(batches),
        remembered=len(found),
        tokens=total_tokens,
    )
    warnings: list[str] = []
    if todo:
        _progress(persona_id, f"Reading documents: {len(found)} of {len(batches)} parts done")
        pool = ThreadPoolExecutor(max_workers=MAP_CONCURRENCY)
        try:
            futures = {pool.submit(_extract, name, batches[index]): index for index in todo}
            for future in as_completed(futures):
                batch = batches[futures[future]]
                try:
                    part_notes = future.result()
                except LlmUnavailableError as exc:
                    log.warning(
                        "draft.part_skipped", document_id=batch.document_id, part=batch.part
                    )
                    warnings.append(_part_warning(batch, exc.message))
                    continue
                found[futures[future]] = part_notes
                with Session(get_engine()) as session:  # saved at once: survives a failure
                    DocumentRepository(session).save_notes(
                        batch.document_id, batch.part, MAP_VERSION, part_notes
                    )
                    PersonaRepository(session).set_draft_progress(
                        persona_id, f"Reading documents: {len(found)} of {len(batches)} parts done"
                    )
                    session.commit()
        finally:
            pool.shutdown(cancel_futures=True)  # a crash stops the calls not yet started

    skipped = len(batches) - len(found)
    if skipped > len(batches) * MAX_SKIPPED_SHARE:
        raise DraftJobError(
            f"{skipped} of {len(batches)} document parts couldn't be read ({warnings[0]}). "
            "What was read is saved: generate again to read only the rest."
        )
    ordered = [
        (batch, note) for position, batch in enumerate(batches) for note in found.get(position, [])
    ]
    notes = [
        Note(
            id=f"n{index}",
            category=note["category"],
            point=note["point"],
            quote=note["quote"],
            document_id=batch.document_id,
            filename=batch.filename,
        )
        for index, (batch, note) in enumerate(ordered, 1)
    ]
    if not notes:
        raise DraftJobError(
            "Nothing in the documents describes how this person thinks or writes. "
            "Upload writing by them."
        )
    return notes, warnings


def _extract(name: str, batch: Batch) -> list[dict[str, str]]:
    result = get_llm_gateway().generate_json(
        _map_messages(name, batch), MapResult, task="draft.map", profile="reader"
    )
    verified = [note for note in result.notes if quote_found(note.quote, batch.text)]
    log.info(
        "draft.batch_mapped",
        document_id=batch.document_id,
        part=batch.part,
        notes=len(verified),
        unverified_dropped=len(result.notes) - len(verified),
    )
    return [
        {
            "category": note.category,
            "point": _clip(note.point, MAX_POINT_CHARS),
            "quote": _clip(
                note.quote,
                MAX_EXCHANGE_QUOTE_CHARS if note.category == EXCHANGE else MAX_QUOTE_CHARS,
            ),
        }
        for note in verified[:MAX_NOTES_PER_BATCH]
    ]


def _write(name: str, notes: Sequence[Note]) -> tuple[SectionsDraft, SectionsDraft, ExamplesDraft]:
    """Soul, Style and Examples+traits, written in parallel. Each call has its own repair
    retry and fallback routes; if one still fails the job fails, and the remembered notes
    make the next attempt start straight at writing."""
    gateway = get_llm_gateway()
    block = _notes_block(notes)

    def call[T: BaseModel](system: str, schema: type[T], task: str) -> Callable[[], T]:
        return lambda: gateway.generate_json(
            _write_messages(system, name, block), schema, task=task
        )

    pool = ThreadPoolExecutor(max_workers=3)
    try:
        soul = pool.submit(call(SOUL_PROMPT, SectionsDraft, "draft.soul"))
        style = pool.submit(call(STYLE_PROMPT, SectionsDraft, "draft.style"))
        examples = pool.submit(call(EXAMPLES_PROMPT, ExamplesDraft, "draft.examples"))
        return soul.result(), style.result(), examples.result()
    finally:
        pool.shutdown(cancel_futures=True)


def _write_issues(name: str, notes: Sequence[Note], markdown: dict[str, str]) -> IssuesDraft:
    headings = "\n".join(
        f"{part}: {heading}" for part, text in markdown.items() for heading in headings_of(text)
    )
    body = f"<headings>\n{escape_delimiters(headings)}\n</headings>\n\n{_notes_block(notes)}"
    return get_llm_gateway().generate_json(
        _write_messages(ISSUES_PROMPT, name, body), IssuesDraft, task="draft.issues"
    )


def _save(
    persona_id: str,
    markdown: dict[str, str],
    examples: ExamplesDraft,
    issues_draft: IssuesDraft | None,
    notes: Sequence[Note],
    warnings: list[str],
) -> None:
    with Session(get_engine()) as session:
        personas = PersonaRepository(session)
        versions = VersionRepository(session)
        persona = personas.get(persona_id)
        if persona is None or persona.draft_status != DraftStatus.RUNNING:
            log.warning("draft.result_discarded", persona_id=persona_id)  # deleted / reset
            return
        draft: PersonaVersion | None = versions.get_by_status(persona_id, VersionStatus.DRAFT)
        if draft is None:
            raise DraftJobError("This persona has no draft. Its data is inconsistent.")
        # Interview off: no new issues, and the old list (about the replaced draft) goes too.
        issues = (
            _issues(issues_draft, notes, markdown, persona_id, draft.id)
            if issues_draft is not None
            else []
        )
        changes = {
            "soul_md": markdown["soul"],
            "style_md": markdown["style"],
            "traits": _traits(examples),
            "good_examples_md": _good_md(examples.good_examples, {n.id: n for n in notes}),
            "bad_examples_md": _bad_md(examples.bad_examples),
        }
        # Edits are locked while running; the revision check is the backstop.
        if not versions.update_draft_if_revision(draft.id, draft.revision, changes):
            raise DraftJobError("The draft changed while generating. Generate again.")
        counts = {kind.value: sum(issue.type == kind for issue in issues) for kind in IssueType}
        IssueRepository(session).replace_for_persona(persona_id, issues)
        persona.draft_status = DraftStatus.IDLE
        persona.draft_error = ""
        persona.draft_progress = ""
        persona.draft_warnings = warnings
        persona.drafted_at = utcnow()
        session.commit()
    log.info("draft.saved", persona_id=persona_id, issues=counts, skipped_parts=len(warnings))
