"""Phase 5: interview batches, merged questions, section rewrites, follow-ups, guards."""

import re
from datetime import timedelta
from typing import Any

import httpx
import openai
import pytest
from conftest import mark_drafted
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import update
from sqlmodel import Session, col

from app.core.config import get_settings
from app.db.models import DraftStatus, Persona, PersonaIssue, PersonaVersion, utcnow
from app.db.session import get_engine
from app.llm.gateway import LlmGateway, Route
from app.schemas.interview import (
    DraftedQuestion,
    IssueOutcome,
    QuestionBatch,
    SectionRewrite,
)
from app.services.interview import replace_section, section_body

API = "/api/v1"
SOUL = (
    "## Who I Am\nI argue about prices.\n\n"
    "## Opinions\nRemote work is great.\n\n"
    "## Psychological Perspectives\n_Not covered by the documents yet._"
)
STYLE = "## Voice Principles\nShort."
# (key, type, section) in creation order; priority puts the conflict first, then the gap.
ISSUES = [
    ("vague_opinion", "vague", "Opinions"),
    ("conflict", "conflict", "Opinions"),
    ("gap", "gap", "Psychological Perspectives"),
    ("vague_voice", "vague", "Voice Principles"),
    ("vague_worldview", "vague", "Worldview"),  # section missing from the draft
    ("vague_boundaries", "vague", "Boundaries"),  # 6th: outside the first batch
]
_SECTION = re.compile(r"^Section: (.+?), part of", re.MULTILINE)
_REF = re.compile(r"^\[(r\d+)\]", re.MULTILINE)


class FakeInterviewLlm:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[dict[str, str]]]] = []
        self.down = False
        self.unsettled: set[str] = set()  # sections whose answers get a follow-up
        self.during_rewrite: Any = None  # side effect run inside the model call

    def parse(self, route: Route, messages: Any, schema: type[BaseModel]) -> BaseModel:
        self.calls.append((schema.__name__, list(messages)))
        if self.down:
            raise openai.APIConnectionError(request=httpx.Request("POST", "https://llm.test"))
        prompt = messages[-1]["content"]
        if schema is QuestionBatch:
            # r1 = conflict, r2 = gap, r3 = vague opinion, r4 = vague voice, r5 = left out.
            return QuestionBatch(
                questions=[
                    DraftedQuestion(refs=["r1", "r3", "r9"], question="Remote work: which?"),
                    DraftedQuestion(refs=["r2"], question="How do people tick?"),
                    DraftedQuestion(refs=["r4", "r1"], question="How do you sound?"),
                    DraftedQuestion(refs=[], question="Orphan question"),
                ]
            )
        if self.during_rewrite:
            self.during_rewrite()
        title = _SECTION.search(prompt).group(1)  # type: ignore[union-attr]
        unsettled = title in self.unsettled
        return SectionRewrite(
            markdown=f"NEW {title}",
            outcomes=[
                IssueOutcome(
                    ref=ref,
                    resolved=not unsettled,
                    follow_up="Which one exactly?" if unsettled else "",
                )
                for ref in _REF.findall(prompt)
            ],
        )

    def count(self, schema: str) -> int:
        return sum(name == schema for name, _ in self.calls)


@pytest.fixture
def llm(monkeypatch: pytest.MonkeyPatch) -> FakeInterviewLlm:
    fake = FakeInterviewLlm()
    monkeypatch.setattr(LlmGateway, "_parse", fake.parse)
    return fake


def _persona_with_issues(client: TestClient, name: str = "Analyst") -> tuple[str, dict[str, str]]:
    persona_id = client.post(f"{API}/personas", json={"name": name}).json()["id"]
    mark_drafted(persona_id)
    draft = client.get(f"{API}/personas/{persona_id}/draft").json()
    response = client.patch(
        f"{API}/personas/{persona_id}/draft",
        json={"revision": draft["revision"], "soul_md": SOUL, "style_md": STYLE},
    )
    assert response.status_code == 200, response.text
    ids: dict[str, str] = {}
    started = utcnow()
    with Session(get_engine()) as session:
        for offset, (key, kind, section) in enumerate(ISSUES):
            issue = PersonaIssue(
                persona_id=persona_id,
                version_id=draft["id"],
                type=kind,
                section=section,
                description=f"About {key}.",
                evidence_json=[{"quote": f"quote {key}", "document_id": "d1", "filename": "a.txt"}],
                created_at=started + timedelta(seconds=offset),
            )
            session.add(issue)
            ids[key] = issue.id
        session.commit()
    return persona_id, ids


def _next(client: TestClient, persona_id: str) -> dict[str, Any]:
    response = client.get(f"{API}/personas/{persona_id}/interview/next")
    assert response.status_code == 200, response.text
    return response.json()


def _submit(client: TestClient, persona_id: str, **body: Any) -> httpx.Response:
    return client.post(f"{API}/personas/{persona_id}/interview/answers", json=body)


def _issues(client: TestClient, persona_id: str) -> dict[str, dict[str, Any]]:
    items = client.get(f"{API}/personas/{persona_id}/issues").json()["items"]
    return {item["id"]: item for item in items}


def _soul(client: TestClient, persona_id: str) -> str:
    return client.get(f"{API}/personas/{persona_id}/draft").json()["soul_md"]


def test_next_batch_merges_related_issues_and_is_stable(
    client: TestClient, llm: FakeInterviewLlm
) -> None:
    persona_id, ids = _persona_with_issues(client)

    batch = _next(client, persona_id)

    assert batch["open_total"] == 6
    asked = [[issue["id"] for issue in q["issues"]] for q in batch["questions"]]
    assert asked == [
        [ids["conflict"], ids["vague_opinion"]],  # merged into one question
        [ids["gap"]],
        [ids["vague_voice"]],
        [ids["vague_worldview"]],  # the model skipped it: template question
    ]
    questions = [q["question"] for q in batch["questions"]]
    assert questions[:3] == ["Remote work: which?", "How do people tick?", "How do you sound?"]
    assert questions[3].startswith("About vague_worldview. What does this mean in practice?")
    assert ids["vague_boundaries"] not in str(asked)

    assert _next(client, persona_id) == batch  # stored: same questions, no new model call
    assert llm.count("QuestionBatch") == 1


def test_answers_rewrite_only_affected_sections_and_resolve(
    client: TestClient, llm: FakeInterviewLlm
) -> None:
    persona_id, ids = _persona_with_issues(client)
    _next(client, persona_id)
    revision = client.get(f"{API}/personas/{persona_id}/draft").json()["revision"]

    response = _submit(
        client,
        persona_id,
        answers=[
            {"issue_ids": [ids["conflict"], ids["vague_opinion"]], "answer": "Both, by seniority."},
            {"issue_ids": [ids["gap"]], "answer": "People follow incentives."},
        ],
        skip_issue_ids=[ids["vague_voice"]],
    )

    assert response.status_code == 200, response.text
    result = response.json()
    assert {(c["section"], c["before"], c["after"]) for c in result["changes"]} == {
        ("Opinions", "Remote work is great.", "NEW Opinions"),
        (
            "Psychological Perspectives",
            "_Not covered by the documents yet._",
            "NEW Psychological Perspectives",
        ),
    }
    assert set(result["resolved_issue_ids"]) == {ids["conflict"], ids["vague_opinion"], ids["gap"]}
    assert result["skipped_issue_ids"] == [ids["vague_voice"]]
    assert (result["follow_up_issue_ids"], result["open_total"]) == ([], 2)

    draft = client.get(f"{API}/personas/{persona_id}/draft").json()
    assert draft["revision"] == revision + 1
    assert draft["soul_md"] == (
        "## Who I Am\nI argue about prices.\n\n## Opinions\nNEW Opinions\n\n"
        "## Psychological Perspectives\nNEW Psychological Perspectives"
    )
    assert draft["style_md"] == STYLE  # skipped: untouched

    # One rewrite call per section, each seeing every answer that touches it.
    opinions_prompt = next(
        m[-1]["content"]
        for name, m in llm.calls
        if name == "SectionRewrite" and "Opinions," in m[-1]["content"]
    )
    assert "[r1] conflict" in opinions_prompt and "[r2] vague" in opinions_prompt
    assert opinions_prompt.count("Answer: Both, by seniority.") == 2

    issues = _issues(client, persona_id)
    assert issues[ids["conflict"]]["status"] == "resolved"
    assert issues[ids["conflict"]]["exchanges"] == [
        {"question": "Remote work: which?", "answer": "Both, by seniority."}
    ]
    assert issues[ids["vague_voice"]]["status"] == "skipped"

    remaining = [i["id"] for q in _next(client, persona_id)["questions"] for i in q["issues"]]
    assert remaining == [ids["vague_worldview"], ids["vague_boundaries"]]


def test_unclear_answer_gets_one_follow_up_then_resolves(
    client: TestClient, llm: FakeInterviewLlm
) -> None:
    persona_id, ids = _persona_with_issues(client)
    _next(client, persona_id)
    llm.unsettled = {"Psychological Perspectives"}

    first = _submit(client, persona_id, answers=[{"issue_ids": [ids["gap"]], "answer": "Hmm."}])

    assert first.json()["follow_up_issue_ids"] == [ids["gap"]]
    follow_up = next(
        q for q in _next(client, persona_id)["questions"] if q["issues"][0]["id"] == ids["gap"]
    )
    assert follow_up["question"] == "Which one exactly?"
    assert [i["id"] for i in follow_up["issues"]] == [ids["gap"]]

    second = _submit(client, persona_id, answers=[{"issue_ids": [ids["gap"]], "answer": "Fear."}])

    assert second.json()["resolved_issue_ids"] == [ids["gap"]]  # no second follow-up
    gap = _issues(client, persona_id)[ids["gap"]]
    assert (gap["status"], gap["question"]) == ("resolved", "")
    assert [e["answer"] for e in gap["exchanges"]] == ["Hmm.", "Fear."]


def test_answer_for_a_missing_section_appends_it(client: TestClient, llm: FakeInterviewLlm) -> None:
    persona_id, ids = _persona_with_issues(client)
    _next(client, persona_id)

    response = _submit(
        client, persona_id, answers=[{"issue_ids": [ids["vague_worldview"]], "answer": "Markets."}]
    )

    assert response.status_code == 200, response.text
    assert _soul(client, persona_id).endswith("## Worldview\nNEW Worldview")


def test_submit_validation_and_guards(client: TestClient, llm: FakeInterviewLlm) -> None:
    persona_id, ids = _persona_with_issues(client)
    other_id, other_ids = _persona_with_issues(client, "Other")
    _next(client, persona_id)

    def status(**body: Any) -> int:
        return _submit(client, persona_id, **body).status_code

    assert status() == 422  # nothing answered or skipped
    assert status(skip_issue_ids=[ids["gap"], ids["gap"]]) == 422
    assert status(answers=[{"issue_ids": [ids["gap"]], "answer": "  "}]) == 422
    assert status(skip_issue_ids=["missing"]) == 404
    assert status(skip_issue_ids=[other_ids["gap"]]) == 404  # another persona's issue
    unasked = {"issue_ids": [ids["vague_boundaries"]], "answer": "x"}
    assert status(answers=[unasked]) == 409
    mixed = {"issue_ids": [ids["conflict"], ids["gap"]], "answer": "x"}
    assert status(answers=[mixed]) == 409  # two different questions

    assert status(skip_issue_ids=[ids["gap"]]) == 200
    assert status(skip_issue_ids=[ids["gap"]]) == 409  # already skipped

    with Session(get_engine()) as session:
        session.execute(
            update(Persona)
            .where(col(Persona.id) == other_id)
            .values(draft_status=DraftStatus.RUNNING)
        )
        session.commit()
    assert client.get(f"{API}/personas/{other_id}/interview/next").status_code == 409
    assert _submit(client, other_id, skip_issue_ids=[other_ids["gap"]]).status_code == 409
    assert client.get(f"{API}/personas/missing/interview/next").status_code == 404


def test_interview_can_be_switched_off(
    client: TestClient, llm: FakeInterviewLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    persona_id, ids = _persona_with_issues(client)
    monkeypatch.setattr(get_settings(), "interview_enabled", False)

    batch = client.get(f"{API}/personas/{persona_id}/interview/next")
    submit = _submit(client, persona_id, skip_issue_ids=[ids["gap"]])

    assert batch.status_code == submit.status_code == 409
    assert "switched off" in batch.json()["error"]["message"]
    assert client.get(f"{API}/health").json()["features"] == {"interview": False}
    assert llm.calls == []


def test_model_failure_saves_nothing(client: TestClient, llm: FakeInterviewLlm) -> None:
    persona_id, ids = _persona_with_issues(client)
    llm.down = True
    unavailable = client.get(f"{API}/personas/{persona_id}/interview/next")
    assert unavailable.status_code == 503
    assert unavailable.json()["error"]["code"] == "LLM_UNAVAILABLE"

    llm.down = False
    _next(client, persona_id)
    llm.down = True
    before = (_soul(client, persona_id), _issues(client, persona_id))

    response = _submit(client, persona_id, answers=[{"issue_ids": [ids["gap"]], "answer": "x"}])

    assert response.status_code == 503
    assert (_soul(client, persona_id), _issues(client, persona_id)) == before


def test_draft_saved_elsewhere_during_rewrite_is_a_conflict(
    client: TestClient, llm: FakeInterviewLlm
) -> None:
    persona_id, ids = _persona_with_issues(client)
    _next(client, persona_id)

    def studio_save() -> None:
        with Session(get_engine()) as session:
            session.execute(
                update(PersonaVersion)
                .where(col(PersonaVersion.persona_id) == persona_id)
                .values(revision=col(PersonaVersion.revision) + 1)
            )
            session.commit()

    llm.during_rewrite = studio_save
    response = _submit(client, persona_id, answers=[{"issue_ids": [ids["gap"]], "answer": "x"}])

    assert response.status_code == 409
    assert "Reload the interview" in response.json()["error"]["message"]
    assert _issues(client, persona_id)[ids["gap"]]["status"] == "open"


def test_section_helpers() -> None:
    markdown = "## A\none\n\n## B\ntwo\n\n## C\nthree"

    assert section_body(markdown, "B") == "two"
    assert section_body(markdown, "Z") == ""
    assert replace_section(markdown, "B", "2") == "## A\none\n\n## B\n2\n\n## C\nthree"
    assert replace_section(markdown, "C", "3") == "## A\none\n\n## B\ntwo\n\n## C\n3"
    assert replace_section(markdown, "Z", "new").endswith("## C\nthree\n\n## Z\nnew")
    assert replace_section("", "A", "x") == "## A\nx"
