"""Interview mode: ask about the issues auto-draft found, a batch at a time, and fold each
answer into the affected section of the draft.

Answer flow: validate → snapshot what the model needs → release the database → one model call
per affected section, in parallel → re-check that nothing moved meanwhile → write the sections
and the issues in one transaction. Any failure saves nothing (the UI keeps the typed answers).
"""

import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog
from sqlmodel import Session

from app.core.config import get_settings
from app.core.errors import ConflictError, NotFoundError
from app.db.models import (
    DraftStatus,
    IssueStatus,
    IssueType,
    Persona,
    PersonaIssue,
    PersonaVersion,
    VersionStatus,
    new_id,
)
from app.llm.gateway import get_llm_gateway
from app.repositories.issue import IssueRepository
from app.repositories.persona import PersonaRepository
from app.repositories.version import VersionRepository
from app.schemas.draft import IssueRead
from app.schemas.interview import (
    MAX_BATCH,
    InterviewBatch,
    InterviewQuestion,
    InterviewResult,
    InterviewSubmit,
    QuestionBatch,
    SectionChange,
    SectionRewrite,
)
from app.services.persona import DRAFT_RUNNING_MESSAGE
from app.services.prompt_composer import escape_delimiters

log = structlog.get_logger(__name__)

REWRITE_CONCURRENCY = 4
INTERVIEW_OFF_MESSAGE = "Interview mode is switched off (INTERVIEW_ENABLED=false in .env)."
MAX_FOLLOW_UPS = 1  # per issue; the answer after a follow-up always resolves it
_MAX_QUESTION_CHARS = 2000
STALE_MESSAGE = (
    "The draft or these issues changed while your answers were processed (another tab?). "
    "Reload the interview and submit again."
)
# Used when the model leaves an issue without a question.
FALLBACK_QUESTIONS = {
    IssueType.CONFLICT: "Your documents pull in different directions here: {description} "
    "Which view do you hold now, or when does each one apply?",
    IssueType.GAP: "{description} What is your view on this, in your own words?",
    IssueType.VAGUE: "{description} What does this mean in practice? Give a concrete example.",
}

_PROMPTS = Path(__file__).resolve().parents[1] / "llm" / "prompts"
QUESTIONS_PROMPT = (_PROMPTS / "interview_questions.md").read_text(encoding="utf-8")
REWRITE_PROMPT = (_PROMPTS / "interview_rewrite.md").read_text(encoding="utf-8")

_HEADING = re.compile(r"^## +(.+?)[ \t]*$", re.MULTILINE)


# ---- section editing (pure) ---------------------------------------------------------------------


def _section_span(markdown: str, title: str) -> tuple[int, int] | None:
    """Start and end of the body under `## title`, or None if there is no such heading."""
    headings = list(_HEADING.finditer(markdown))
    for index, heading in enumerate(headings):
        if heading.group(1) == title:
            end = headings[index + 1].start() if index + 1 < len(headings) else len(markdown)
            return heading.end(), end
    return None


def section_body(markdown: str, title: str) -> str:
    span = _section_span(markdown, title)
    return markdown[span[0] : span[1]].strip() if span else ""


def replace_section(markdown: str, title: str, body: str) -> str:
    """Swap the body under `## title`. A missing section (renamed or deleted in Studio) is
    appended, so an answer is never lost."""
    span = _section_span(markdown, title)
    if span is None:
        return f"{markdown.rstrip()}\n\n## {title}\n{body}".lstrip()
    rest = markdown[span[1] :]
    return f"{markdown[: span[0]]}\n{body}" + (f"\n\n{rest}" if rest else "")


def _field_for(draft: PersonaVersion, title: str) -> str:
    """Headings are designed per persona, so the draft itself says where one lives. A heading
    found in neither part (renamed in Studio) is appended to the Soul."""
    return "style_md" if _section_span(draft.style_md, title) else "soul_md"


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


# ---- model inputs -------------------------------------------------------------------------------


@dataclass(frozen=True)
class AskedIssue:
    """A plain snapshot of an issue: the model calls run after the session is released."""

    issue_id: str
    type: str
    section: str
    description: str
    evidence: list[dict[str, Any]]
    question: str = ""
    exchanges: list[dict[str, str]] = field(default_factory=list)
    answer: str = ""

    @classmethod
    def of(cls, issue: PersonaIssue, answer: str = "") -> "AskedIssue":
        return cls(
            issue_id=issue.id,
            type=issue.type,
            section=issue.section,
            description=issue.description,
            evidence=list(issue.evidence_json),
            question=issue.question,
            exchanges=list(issue.exchanges_json),
            answer=answer,
        )

    def describe(self, ref: str) -> str:
        lines = [f"[{ref}] {self.type} in {self.section}: {self.description}"]
        lines += [f'  - "{item["quote"]}" ({item["filename"]})' for item in self.evidence]
        return "\n".join(lines)


def _questions_messages(name: str, refs: dict[str, AskedIssue]) -> list[dict[str, str]]:
    issues = "\n".join(issue.describe(ref) for ref, issue in refs.items())
    return [
        {"role": "system", "content": QUESTIONS_PROMPT},
        {
            "role": "user",
            "content": f"Person: {name}\n\n<data>\n{escape_delimiters(issues)}\n</data>",
        },
    ]


def _rewrite_messages(
    name: str, title: str, target: str, body: str, refs: dict[str, AskedIssue]
) -> list[dict[str, str]]:
    part = "SOUL (who I am and how I think)" if target == "soul_md" else "STYLE (how I talk)"
    blocks = []
    for ref, issue in refs.items():
        lines = [issue.describe(ref)]
        lines += [
            f"  Earlier question: {item['question']}\n  Earlier answer: {item['answer']}"
            for item in issue.exchanges
        ]
        lines.append(f"  Question: {issue.question}\n  Answer: {issue.answer}")
        blocks.append("\n".join(lines))
    issues = "\n\n".join(blocks)
    return [
        {"role": "system", "content": REWRITE_PROMPT},
        {
            "role": "user",
            "content": f"Person: {name}\nSection: {title}, part of the {part}\n\n"
            f"<section>\n{escape_delimiters(body)}\n</section>\n\n"
            f"<data>\n{escape_delimiters(issues)}\n</data>",
        },
    ]


# ---- service ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Rewrite:
    markdown: str
    outcomes: dict[str, tuple[bool, str]]  # issue_id -> (resolved, follow-up question)


class InterviewService:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.personas = PersonaRepository(session)
        self.versions = VersionRepository(session)
        self.issues = IssueRepository(session)

    def _require_persona(self, persona_id: str) -> Persona:
        if not get_settings().interview_enabled:
            raise ConflictError(INTERVIEW_OFF_MESSAGE)
        persona = self.personas.get(persona_id)
        if persona is None:
            raise NotFoundError("Persona not found.")
        if persona.draft_status == DraftStatus.RUNNING:  # its issues are about to be replaced
            raise ConflictError(DRAFT_RUNNING_MESSAGE)
        return persona

    def _require_draft(self, persona_id: str) -> PersonaVersion:
        draft = self.versions.get_by_status(persona_id, VersionStatus.DRAFT)
        if draft is None:
            log.error("interview.draft_missing", persona_id=persona_id)
            raise ConflictError("This persona has no draft. Its data is inconsistent.")
        return draft

    # ---- questions --------------------------------------------------------------------------

    def next_batch(self, persona_id: str) -> InterviewBatch:
        """The open issues to ask about now (at most MAX_BATCH, by priority). Questions are
        written once and stored, so reloading the page is instant and stable."""
        log.info("interview.next", persona_id=persona_id)
        persona = self._require_persona(persona_id)
        issues, _ = self.issues.list_for_persona(persona_id, IssueStatus.OPEN, MAX_BATCH, 0)
        unasked = [AskedIssue.of(issue) for issue in issues if not issue.question]
        if unasked:
            name = persona.name
            self.session.rollback()  # no read transaction held during the model call
            for issue_ids, question in self._write_questions(name, unasked):
                group = new_id()
                for issue_id in issue_ids:
                    self.issues.set_question_if_unasked(issue_id, question, group)
            self.session.commit()
        return self._current_batch(persona_id)

    def _write_questions(
        self, name: str, unasked: Sequence[AskedIssue]
    ) -> list[tuple[list[str], str]]:
        refs = {f"r{index}": issue for index, issue in enumerate(unasked, 1)}
        result = get_llm_gateway().generate_json(
            _questions_messages(name, refs),
            QuestionBatch,
            task="interview.questions",
            profile="interview",
        )
        questions: list[tuple[list[str], str]] = []
        covered: set[str] = set()
        for item in result.questions:
            item_refs = [
                ref for ref in dict.fromkeys(item.refs) if ref in refs and ref not in covered
            ]
            if item_refs and item.question.strip():
                covered.update(item_refs)
                questions.append(
                    (
                        [refs[ref].issue_id for ref in item_refs],
                        _clip(item.question, _MAX_QUESTION_CHARS),
                    )
                )
        for ref, issue in refs.items():
            if ref not in covered:
                log.info("interview.question_fallback", issue_id=issue.issue_id)
                template = FALLBACK_QUESTIONS[IssueType(issue.type)]
                question = template.format(description=issue.description.rstrip())
                questions.append(([issue.issue_id], _clip(question, _MAX_QUESTION_CHARS)))
        log.info(
            "interview.questions_written",
            issues=len(refs),
            questions=len(questions),
            merged=len(refs) - len(questions),
        )
        return questions

    def _current_batch(self, persona_id: str) -> InterviewBatch:
        issues, open_total = self.issues.list_for_persona(
            persona_id, IssueStatus.OPEN, MAX_BATCH, 0
        )
        groups: dict[str, list[PersonaIssue]] = {}
        for issue in issues:
            if issue.question:
                groups.setdefault(issue.question_group or issue.id, []).append(issue)
        return InterviewBatch(
            questions=[
                InterviewQuestion(
                    group_id=group,
                    question=members[0].question,
                    issues=[IssueRead.model_validate(member) for member in members],
                )
                for group, members in groups.items()
            ],
            open_total=open_total,
        )

    # ---- answers ----------------------------------------------------------------------------

    def submit(self, persona_id: str, data: InterviewSubmit) -> InterviewResult:
        log.info(
            "interview.submit",
            persona_id=persona_id,
            answers=len(data.answers),
            skips=len(data.skip_issue_ids),
        )
        persona = self._require_persona(persona_id)
        all_ids = [i for item in data.answers for i in item.issue_ids] + data.skip_issue_ids
        found = self._open_issues(persona_id, all_ids)
        for item in data.answers:
            members = [found[issue_id] for issue_id in item.issue_ids]
            if any(not issue.question for issue in members):
                raise ConflictError("Load the questions before answering them.")
            if len({issue.question_group for issue in members}) != 1:
                raise ConflictError("Issues from different questions need separate answers.")

        draft = self._require_draft(persona_id)
        draft_id, revision = draft.id, draft.revision
        asked = [
            AskedIssue.of(found[issue_id], item.answer)
            for item in data.answers
            for issue_id in item.issue_ids
        ]
        by_section: dict[str, list[AskedIssue]] = {}
        for issue in asked:
            by_section.setdefault(issue.section, []).append(issue)
        fields = {title: _field_for(draft, title) for title in by_section}
        bodies = {title: section_body(getattr(draft, fields[title]), title) for title in by_section}
        name = persona.name
        self.session.rollback()  # release the database while the model works

        rewrites = self._rewrite_sections(name, by_section, fields, bodies)
        return self._save(persona_id, draft_id, revision, all_ids, asked, data, rewrites)

    def _open_issues(self, persona_id: str, issue_ids: list[str]) -> dict[str, PersonaIssue]:
        found = self.issues.get_many(persona_id, issue_ids)
        if missing := [issue_id for issue_id in issue_ids if issue_id not in found]:
            raise NotFoundError(
                "Issue not found for this persona.",
                details=[{"issue_id": issue_id} for issue_id in missing],
            )
        if closed := [i for i in issue_ids if found[i].status != IssueStatus.OPEN]:
            raise ConflictError(
                "Some of these issues were already answered or skipped (another tab?). "
                "Reload the interview.",
                details=[{"issue_id": issue_id} for issue_id in closed],
            )
        return found

    def _rewrite_sections(
        self,
        name: str,
        by_section: dict[str, list[AskedIssue]],
        fields: dict[str, str],
        bodies: dict[str, str],
    ) -> dict[str, _Rewrite]:
        if not by_section:
            return {}
        gateway = get_llm_gateway()

        def rewrite(title: str) -> _Rewrite:
            refs = {f"r{index}": issue for index, issue in enumerate(by_section[title], 1)}
            result = gateway.generate_json(
                _rewrite_messages(name, title, fields[title], bodies[title], refs),
                SectionRewrite,
                task="interview.rewrite",
                profile="interview",
            )
            outcomes = {
                refs[outcome.ref].issue_id: (outcome.resolved, outcome.follow_up.strip())
                for outcome in result.outcomes
                if outcome.ref in refs
            }
            for issue in refs.values():  # no verdict: the answer was applied, call it settled
                outcomes.setdefault(issue.issue_id, (True, ""))
            return _Rewrite(result.markdown.strip(), outcomes)

        pool = ThreadPoolExecutor(max_workers=REWRITE_CONCURRENCY)
        try:
            return dict(zip(by_section, pool.map(rewrite, by_section), strict=True))
        finally:
            pool.shutdown(cancel_futures=True)

    def _save(
        self,
        persona_id: str,
        draft_id: str,
        revision: int,
        all_ids: list[str],
        asked: Sequence[AskedIssue],
        data: InterviewSubmit,
        rewrites: dict[str, _Rewrite],
    ) -> InterviewResult:
        # Re-check everything the model work relied on: a stale write would lose an edit.
        self._require_persona(persona_id)
        found = self._open_issues(persona_id, all_ids)
        draft = self.versions.get(draft_id)
        if draft is None or draft.status != VersionStatus.DRAFT or draft.revision != revision:
            raise ConflictError(STALE_MESSAGE)

        markdown = {"soul_md": draft.soul_md, "style_md": draft.style_md}
        changes: list[SectionChange] = []
        for title, rewrite in rewrites.items():
            target = _field_for(draft, title)
            before = section_body(markdown[target], title)
            markdown[target] = replace_section(markdown[target], title, rewrite.markdown)
            changes.append(SectionChange(section=title, before=before, after=rewrite.markdown))
        if rewrites and not self.versions.update_draft_if_revision(draft_id, revision, markdown):
            self.session.rollback()
            raise ConflictError(STALE_MESSAGE)

        resolved: list[str] = []
        follow_ups: list[str] = []
        outcomes = {k: v for rewrite in rewrites.values() for k, v in rewrite.outcomes.items()}
        for item in asked:
            issue = found[item.issue_id]
            issue.exchanges_json = [
                *issue.exchanges_json,
                {"question": issue.question, "answer": item.answer},
            ]
            settled, follow_up = outcomes[item.issue_id]
            if settled or not follow_up or len(issue.exchanges_json) > MAX_FOLLOW_UPS:
                issue.status = IssueStatus.RESOLVED
                issue.question = ""
                resolved.append(issue.id)
            else:
                issue.question = _clip(follow_up, _MAX_QUESTION_CHARS)
                issue.question_group = new_id()  # asked on its own
                follow_ups.append(issue.id)
        for issue_id in data.skip_issue_ids:
            found[issue_id].status = IssueStatus.SKIPPED
        self.session.commit()

        _, open_total = self.issues.list_for_persona(persona_id, IssueStatus.OPEN, 1, 0)
        log.info(
            "interview.saved",
            persona_id=persona_id,
            sections=len(changes),
            resolved=len(resolved),
            follow_ups=len(follow_ups),
            skipped=len(data.skip_issue_ids),
        )
        return InterviewResult(
            changes=changes,
            resolved_issue_ids=resolved,
            follow_up_issue_ids=follow_ups,
            skipped_issue_ids=list(data.skip_issue_ids),
            open_total=open_total,
        )
