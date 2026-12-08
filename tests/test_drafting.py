"""Auto-draft: read (map, remembered per part) → write (Soul, Style, Examples in parallel,
then issues), verified evidence, skipped parts and the draft lock."""

import re
from typing import Any

import httpx
import openai
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError
from sqlalchemy import update
from sqlmodel import Session, col

from app.core.config import get_settings
from app.db.models import DraftStatus, Persona
from app.db.session import get_engine
from app.llm.gateway import LlmGateway, Route, get_llm_gateway
from app.schemas.draft import (
    BadExample,
    DraftIssue,
    ExamplesDraft,
    GoodExample,
    IssuesDraft,
    MapNote,
    MapResult,
    Section,
    SectionsDraft,
    TraitsDraft,
)
from app.services.persona_builder import (
    INTERRUPTED_ERROR,
    clean_heading,
    quote_found,
    recover_interrupted_drafts,
)

API = "/api/v1"
ESSAY_A = (
    "I believe prices are arguments people make with money.\n\n"
    "Remote work is a gift to deep thinkers who hate interruptions."
)
ESSAY_B = "Remote work quietly destroys the apprenticeship model that trained me."

# The fake model offers every note for every excerpt; only quotes found in the excerpt survive.
# With ESSAY_A then ESSAY_B that gives n1 belief, n2 opinion, n3 exchange (a.txt), n4 (b.txt).
CANDIDATE_NOTES = [
    MapNote(category="belief", point="Prices are arguments.", quote="prices are ARGUMENTS people"),
    MapNote(
        category="opinion",
        point="On remote work: good for deep work.",
        quote="Remote work is a gift … deep thinkers",
    ),
    MapNote(
        category="exchange",
        point="Asked whether remote work helps.",
        quote="Remote work is a gift to deep thinkers who hate interruptions.",
    ),
    MapNote(
        category="opinion",
        point="On remote work: kills apprenticeship.",
        quote="Remote work quietly destroys the apprenticeship model",
    ),
    MapNote(category="belief", point="Loves cats.", quote="I have always loved cats"),
]
SOUL = SectionsDraft(
    sections=[
        Section(heading="## 1. **Pricing Philosophy**", body="I argue about prices.\n## Sub\nmore"),
        Section(heading="pricing philosophy", body="A repeated heading is dropped."),
        Section(heading="Empty", body="  "),
    ]
)
STYLE = SectionsDraft(sections=[Section(heading="Short Sentences", body="Short and punchy.")])
ISSUES = IssuesDraft(
    issues=[
        DraftIssue(
            type="vague",
            part="soul",
            section="Pricing Philosophy",
            description="Too broad.",
            note_ids=["n1"],
        ),
        DraftIssue(
            type="conflict",
            part="soul",
            section="PRICING PHILOSOPHY",  # headings match case-insensitively
            description="Remote work: gift or harm?",
            note_ids=["n2", "n4", "n2"],
        ),
        DraftIssue(
            type="gap",
            part="soul",
            section="Psychological Perspectives",  # new heading: added as an empty section
            description="None.",
            note_ids=[],
        ),
        DraftIssue(
            type="conflict",
            part="soul",
            section="Pricing Philosophy",
            description="Invented.",
            note_ids=["n2", "n99"],
        ),
        DraftIssue(
            type="vague", part="style", section="No Such Heading", description="x", note_ids=[]
        ),
    ]
)


def _examples(writer_input: str) -> ExamplesDraft:
    exchange = re.search(r"\[(n\d+)\] \(exchange\)", writer_input)
    return ExamplesDraft(
        traits=TraitsDraft(
            formality=9,
            directness=0,
            humor=3,
            verbosity=2,
            warmth=4,
            certainty=5,
            pushback=True,
            use_examples=False,
        ),
        good_examples=[
            GoodExample(
                question="Does remote work help?",
                answer="The model's own copy is never used.",
                note_id=exchange.group(1) if exchange else "",
            ),
            GoodExample(question="What is a price?", answer="An argument.", note_id=""),
        ],
        bad_examples=[
            BadExample(question="Is remote work good?", answer="It depends.", why_bad="Hedging.")
        ],
    )


def _invalid_output() -> ValidationError:
    try:
        MapResult.model_validate({"notes": "not a list"})
    except ValidationError as exc:
        return exc
    raise AssertionError("expected a ValidationError")


def _connection_error() -> openai.APIConnectionError:
    return openai.APIConnectionError(request=httpx.Request("POST", "https://llm.test"))


class FakeBuilderLlm:
    """Replaces the structured-output call. Records (provider, task, messages) per call; the
    task is the schema name, or soul/style for the two SectionsDraft calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, list[dict[str, str]]]] = []
        self.down: set[str] = set()  # providers that always fail
        self.unreadable: set[str] = set()  # excerpts containing one of these always fail
        self.queued: dict[tuple[str, str], list[Exception]] = {}  # raised once each, in order

    def parse(self, route: Route, messages: Any, schema: type[BaseModel]) -> BaseModel:
        # Set on the class as an already-bound method, so it isn't re-bound to the gateway.
        system, user = messages[0]["content"], messages[1]["content"]
        task = schema.__name__
        if schema is SectionsDraft:
            task = "soul" if "Your part: the SOUL" in system else "style"
        self.calls.append((route.provider, task, list(messages)))
        if route.provider in self.down or (
            schema is MapResult and any(text in user for text in self.unreadable)
        ):
            raise _connection_error()
        if queue := self.queued.get((route.provider, task)):
            raise queue.pop(0)
        return {
            "MapResult": lambda: MapResult(notes=CANDIDATE_NOTES),
            "soul": lambda: SOUL,
            "style": lambda: STYLE,
            "ExamplesDraft": lambda: _examples(user),
            "IssuesDraft": lambda: ISSUES,
        }[task]()

    def calls_for(self, task: str) -> list[tuple[str, str, list[dict[str, str]]]]:
        return [call for call in self.calls if call[1] == task]


@pytest.fixture
def llm(monkeypatch: pytest.MonkeyPatch) -> FakeBuilderLlm:
    fake = FakeBuilderLlm()
    monkeypatch.setattr(LlmGateway, "_parse", fake.parse)
    return fake


def _upload(client: TestClient, persona_id: str, filename: str, text: str) -> None:
    response = client.post(
        f"{API}/personas/{persona_id}/documents", files={"file": (filename, text.encode())}
    )
    assert response.status_code == 202, response.text


def _persona_with_documents(client: TestClient, *texts: str, name: str = "Analyst") -> str:
    persona_id = client.post(f"{API}/personas", json={"name": name}).json()["id"]
    for index, text in enumerate(texts):
        _upload(client, persona_id, f"{'abcdefgh'[index]}.txt", text)
    return persona_id


def _generate(client: TestClient, persona_id: str, overwrite: bool = False) -> httpx.Response:
    # TestClient runs the background job before returning.
    return client.post(
        f"{API}/personas/{persona_id}/draft/generate", params={"overwrite": overwrite}
    )


def _persona(client: TestClient, persona_id: str) -> dict[str, Any]:
    return client.get(f"{API}/personas/{persona_id}").json()


def _draft(client: TestClient, persona_id: str) -> dict[str, Any]:
    return client.get(f"{API}/personas/{persona_id}/draft").json()


def _set_draft_status(persona_id: str, status: DraftStatus) -> None:
    with Session(get_engine()) as session:
        session.execute(
            update(Persona).where(col(Persona.id) == persona_id).values(draft_status=status)
        )
        session.commit()


def test_generate_drafts_persona_with_designed_sections_and_verified_evidence(
    client: TestClient, llm: FakeBuilderLlm
) -> None:
    persona_id = _persona_with_documents(client, ESSAY_A, ESSAY_B)

    started = _generate(client, persona_id)

    assert started.status_code == 202, started.text
    assert started.json()["draft_status"] == "running"
    persona = _persona(client, persona_id)
    assert (persona["draft_status"], persona["draft_error"]) == ("idle", "")
    assert (persona["draft_progress"], persona["draft_warnings"]) == ("", [])
    assert persona["drafted_at"] and persona["draft_editable"]

    draft = _draft(client, persona_id)
    # Model-designed headings, cleaned; repeats, empty sections and inner headings removed.
    # The gap's new heading is added as an empty section for the interview to fill.
    assert draft["soul_md"] == (
        "## Pricing Philosophy\nI argue about prices.\nSub\nmore\n\n"
        "## Psychological Perspectives\n_Not covered by the documents yet._"
    )
    assert draft["style_md"] == "## Short Sentences\nShort and punchy."
    # A real example's answer is the verified quote, labelled with its source.
    assert draft["good_examples_md"] == (
        "**Q:** Does remote work help?\n"
        "**A:** Remote work is a gift to deep thinkers who hate interruptions.\n"
        "_From documents: a.txt_\n\n"
        "**Q:** What is a price?\n**A:** An argument."
    )
    assert "**Why it's wrong:** Hedging." in draft["bad_examples_md"]
    assert (draft["traits"]["formality"], draft["traits"]["directness"]) == (5, 1)  # clamped

    # One map call per part; Soul, Style and Examples get the same verified notes.
    assert len(llm.calls_for("MapResult")) == 2
    writer_inputs = {llm.calls_for(task)[0][2][1]["content"] for task in ("soul", "style")}
    assert len(writer_inputs) == 1
    writer_input = writer_inputs.pop()
    assert "[n4] (opinion)" in writer_input and "[n5]" not in writer_input
    assert "cats" not in writer_input
    issues_input = llm.calls_for("IssuesDraft")[0][2][1]["content"]
    assert "soul: Pricing Philosophy\nstyle: Short Sentences" in issues_input

    issues = client.get(f"{API}/personas/{persona_id}/issues").json()
    # Dropped: the conflict citing an unknown note, the vague point on an unknown heading.
    assert issues["total"] == 3
    conflict, gap, vague = issues["items"]  # conflicts first, then gaps, then vague
    assert (conflict["type"], conflict["section"], conflict["status"]) == (
        "conflict",
        "Pricing Philosophy",
        "open",
    )
    assert [(e["filename"], e["quote"]) for e in conflict["evidence"]] == [
        ("a.txt", "Remote work is a gift … deep thinkers"),
        ("b.txt", "Remote work quietly destroys the apprenticeship model"),
    ]
    assert (gap["section"], gap["evidence"]) == ("Psychological Perspectives", [])
    assert vague["evidence"][0]["quote"] == "prices are ARGUMENTS people"

    url = f"{API}/personas/{persona_id}/issues"
    assert client.get(url, params={"status": "resolved"}).json()["total"] == 0
    assert client.get(url, params={"status": "bogus"}).status_code == 422
    assert client.get(f"{API}/personas/missing/issues").status_code == 404


def test_regenerate_reads_only_parts_not_read_before(
    client: TestClient, llm: FakeBuilderLlm
) -> None:
    persona_id = _persona_with_documents(client, ESSAY_A, ESSAY_B)
    _generate(client, persona_id)
    assert len(llm.calls_for("MapResult")) == 2

    _generate(client, persona_id, overwrite=True)
    assert len(llm.calls_for("MapResult")) == 2  # both parts remembered: straight to writing
    assert len(llm.calls_for("soul")) == 2

    _upload(client, persona_id, "c.txt", "Pricing is a conversation, never a spreadsheet.")
    _generate(client, persona_id, overwrite=True)
    assert len(llm.calls_for("MapResult")) == 3  # only the new document is read
    assert _persona(client, persona_id)["draft_status"] == "idle"


def test_unreadable_parts_are_skipped_up_to_a_limit(
    client: TestClient, llm: FakeBuilderLlm
) -> None:
    llm.unreadable = {"apprenticeship"}

    # 1 of 2 parts unreadable: too many, the job fails, but the readable part is remembered.
    persona_id = _persona_with_documents(client, ESSAY_A, ESSAY_B)
    _generate(client, persona_id)
    persona = _persona(client, persona_id)
    assert persona["draft_status"] == "failed"
    assert "1 of 2 document parts couldn't be read" in persona["draft_error"]
    assert "'b.txt'" in persona["draft_error"] and "language model" in persona["draft_error"]
    llm.unreadable = set()
    reads = len(llm.calls_for("MapResult"))
    _generate(client, persona_id)
    assert len(llm.calls_for("MapResult")) == reads + 1  # only b.txt again
    assert _persona(client, persona_id)["draft_status"] == "idle"

    # 1 of 5 parts unreadable: within the limit, drafted without it and reported.
    llm.unreadable = {"apprenticeship"}
    others = [f"{ESSAY_A}\n\nEssay {number}." for number in range(4)]
    other_id = _persona_with_documents(client, ESSAY_B, *others, name="Second")
    _generate(client, other_id)
    persona = _persona(client, other_id)
    assert persona["draft_status"] == "idle"
    assert len(persona["draft_warnings"]) == 1
    assert persona["draft_warnings"][0].startswith("Part 1 of 1 of 'a.txt' couldn't be read")


def test_interview_switched_off_drafts_without_issues(
    client: TestClient, llm: FakeBuilderLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    persona_id = _persona_with_documents(client, ESSAY_A, ESSAY_B)
    _generate(client, persona_id)
    assert client.get(f"{API}/personas/{persona_id}/issues").json()["total"] == 3
    monkeypatch.setattr(get_settings(), "interview_enabled", False)

    _generate(client, persona_id, overwrite=True)

    assert _persona(client, persona_id)["draft_status"] == "idle"
    assert len(llm.calls_for("IssuesDraft")) == 1  # only the first run asked for issues
    soul = _draft(client, persona_id)["soul_md"]
    assert soul == "## Pricing Philosophy\nI argue about prices.\nSub\nmore"  # no gap section
    assert client.get(f"{API}/personas/{persona_id}/issues").json()["total"] == 0  # old list gone


def test_manual_editing_opens_only_after_the_first_auto_draft(
    client: TestClient, llm: FakeBuilderLlm
) -> None:
    persona_id = _persona_with_documents(client, ESSAY_A)
    assert _persona(client, persona_id)["draft_editable"] is False

    locked = client.patch(f"{API}/personas/{persona_id}/draft", json={"revision": 1, "note": "x"})
    assert locked.status_code == 409
    assert "Generate a draft" in locked.json()["error"]["message"]

    _generate(client, persona_id)
    draft = _draft(client, persona_id)
    edited = client.patch(
        f"{API}/personas/{persona_id}/draft",
        json={"revision": draft["revision"], "note": "reviewed"},
    )
    assert edited.status_code == 200, edited.text
    assert client.post(f"{API}/personas/{persona_id}/publish").status_code == 200


def test_generate_guards(
    client: TestClient, llm: FakeBuilderLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_id = client.post(f"{API}/personas", json={"name": "Empty"}).json()["id"]
    assert _generate(client, empty_id).status_code == 409  # no ready documents
    assert _generate(client, "missing").status_code == 404

    persona_id = _persona_with_documents(client, ESSAY_A)
    _generate(client, persona_id)
    replace = _generate(client, persona_id)
    assert replace.status_code == 409  # the draft has content now
    assert replace.json()["error"]["details"][0]["field"] == "overwrite"
    assert _generate(client, persona_id, overwrite=True).status_code == 202

    monkeypatch.setattr(get_llm_gateway(), "builder_routes", [])
    no_llm = _generate(client, persona_id, overwrite=True)
    assert no_llm.status_code == 503
    assert no_llm.json()["error"]["code"] == "LLM_UNAVAILABLE"
    assert _persona(client, persona_id)["draft_status"] == "idle"  # nothing was started


def test_draft_is_locked_while_running_and_restart_releases_it(
    client: TestClient, llm: FakeBuilderLlm
) -> None:
    persona_id = _persona_with_documents(client, ESSAY_A)
    _generate(client, persona_id)
    _set_draft_status(persona_id, DraftStatus.RUNNING)
    revision = _draft(client, persona_id)["revision"]

    assert _persona(client, persona_id)["draft_editable"] is False
    patch = client.patch(f"{API}/personas/{persona_id}/draft", json={"revision": revision})
    assert patch.status_code == 409
    assert client.post(f"{API}/personas/{persona_id}/publish").status_code == 409
    assert client.delete(f"{API}/personas/{persona_id}").status_code == 409
    assert _generate(client, persona_id, overwrite=True).status_code == 409

    recover_interrupted_drafts()

    persona = _persona(client, persona_id)
    assert (persona["draft_status"], persona["draft_error"]) == ("failed", INTERRUPTED_ERROR)
    assert persona["draft_editable"] is True
    assert _generate(client, persona_id, overwrite=True).status_code == 202


def test_llm_failure_fails_the_job_and_keeps_the_previous_draft(
    client: TestClient, llm: FakeBuilderLlm
) -> None:
    persona_id = _persona_with_documents(client, ESSAY_A)
    _generate(client, persona_id)
    issues_url = f"{API}/personas/{persona_id}/issues"
    before = (_draft(client, persona_id), client.get(issues_url).json())
    llm.down = {"openai", "groq"}

    assert _generate(client, persona_id, overwrite=True).status_code == 202

    persona = _persona(client, persona_id)
    assert persona["draft_status"] == "failed"
    assert "language model" in persona["draft_error"]
    assert (_draft(client, persona_id), client.get(issues_url).json()) == before


def test_invalid_output_gets_one_repair_retry_then_falls_back(
    client: TestClient, llm: FakeBuilderLlm
) -> None:
    persona_id = _persona_with_documents(client, ESSAY_A)
    llm.queued[("openai", "ExamplesDraft")] = [_invalid_output(), _invalid_output()]

    _generate(client, persona_id)

    calls = llm.calls_for("ExamplesDraft")
    assert [provider for provider, _, _ in calls] == ["openai", "openai", "groq"]
    repair_note = calls[1][2][-1]["content"]
    assert repair_note.startswith("Your previous reply was rejected (notes:")
    assert len(llm.calls_for("soul")) == 1  # the other parts aren't redone
    assert _persona(client, persona_id)["draft_status"] == "idle"


def test_input_cap_fails_fast_without_calling_the_model(
    client: TestClient, llm: FakeBuilderLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    persona_id = _persona_with_documents(client, ESSAY_A)
    monkeypatch.setattr(get_settings(), "draft_max_input_tokens", 10)

    _generate(client, persona_id)

    persona = _persona(client, persona_id)
    assert persona["draft_status"] == "failed"
    assert "DRAFT_MAX_INPUT_TOKENS" in persona["draft_error"]
    assert llm.calls == []


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("## 1. **Kitchen Philosophy**", "Kitchen Philosophy"),
        ("2026 Goals", "2026 Goals"),  # a leading number that isn't numbering stays
        ("  On\nDeath  ", "On Death"),
        ("#", ""),
    ],
)
def test_clean_heading(raw: str, clean: str) -> None:
    assert clean_heading(raw) == clean


@pytest.mark.parametrize(
    ("quote", "found"),
    [
        ("prices are arguments", True),
        ("PRICES — are   arguments!", True),  # case, punctuation and spacing ignored
        ("I believe prices … with money", True),  # ellipsis joins two real fragments
        ("prices are opinions", False),
        ("arguments people make with money\n\nRemote work", True),
        ("rice", False),  # whole words only
        ("...", False),
        ("", False),
    ],
)
def test_quote_found(quote: str, found: bool) -> None:
    assert quote_found(quote, ESSAY_A) is found
