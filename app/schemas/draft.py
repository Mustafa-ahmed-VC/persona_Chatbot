"""Auto-draft: the JSON contracts the builder model must return, and the issue DTO.

The LLM-facing models carry no defaults or value constraints: the provider's strict JSON
schema mode rejects most of them. Ranges are enforced after parsing instead.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

NoteCategory = Literal[
    "belief",
    "opinion",
    "reasoning",
    "psychology",
    "influence",
    "vocabulary",
    "tension",
    "boundary",
    "pet_peeve",
    "voice",
    "reaction",
    "phrase_used",
    "phrase_avoided",
    "rhetoric",
    "exchange",
]


class MapNote(BaseModel):
    category: NoteCategory
    point: str = Field(description="One specific sentence about the author.")
    quote: str = Field(description="Words copied exactly from the excerpt that show the point.")


class MapResult(BaseModel):
    notes: list[MapNote]


class Section(BaseModel):
    heading: str = Field(description="A short heading designed for this person.")
    body: str


class SectionsDraft(BaseModel):
    """Soul or Style: sections whose headings the model designs for this person."""

    sections: list[Section]

    @model_validator(mode="after")
    def _has_substance(self) -> "SectionsDraft":
        # Rejected output gets one repair retry in the gateway.
        if not any(section.heading.strip() and section.body.strip() for section in self.sections):
            raise ValueError("sections must hold at least one section with a heading and a body")
        return self


class TraitsDraft(BaseModel):
    formality: int
    directness: int
    humor: int
    verbosity: int
    warmth: int
    certainty: int
    pushback: bool
    use_examples: bool


class GoodExample(BaseModel):
    question: str
    answer: str
    note_id: str = Field(
        description="For a real exchange from the documents: the id of its exchange note "
        "(e.g. n7). Empty for an invented example."
    )


class BadExample(BaseModel):
    question: str
    answer: str
    why_bad: str


class ExamplesDraft(BaseModel):
    traits: TraitsDraft
    good_examples: list[GoodExample]
    bad_examples: list[BadExample]

    @model_validator(mode="after")
    def _has_substance(self) -> "ExamplesDraft":
        if not self.good_examples:
            raise ValueError("good_examples must not be empty")
        return self


class DraftIssue(BaseModel):
    type: Literal["gap", "vague", "conflict"]
    part: Literal["soul", "style"]
    section: str = Field(
        description="The exact heading the issue is about; for a gap, a new heading is allowed."
    )
    description: str
    note_ids: list[str] = Field(
        description="Ids of the notes this is about (e.g. n12): two or more for a conflict, "
        "the vague note for vague, none for a gap."
    )


class IssuesDraft(BaseModel):
    issues: list[DraftIssue]


class Evidence(BaseModel):
    quote: str
    document_id: str
    filename: str


class Exchange(BaseModel):
    question: str
    answer: str


class IssueRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    persona_id: str
    version_id: str
    type: str
    section: str
    description: str
    evidence: list[Evidence] = Field(validation_alias="evidence_json")
    status: str
    question: str  # the pending interview question; "" until asked
    exchanges: list[Exchange] = Field(validation_alias="exchanges_json")
    created_at: datetime


IssueStatusFilter = Literal["open", "resolved", "skipped"]
