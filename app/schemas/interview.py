"""Interview mode: API DTOs and the JSON contracts the interview model must return.

Issues are named to the model by short refs (r1, r2…) instead of UUIDs, so a typo in a long
id can't silently detach an answer from its issue.
"""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.schemas.draft import IssueRead

MAX_ANSWER_CHARS = 4000
MAX_BATCH = 5  # questions shown together

AnswerText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_ANSWER_CHARS)
]
IssueId = Annotated[str, StringConstraints(min_length=1, max_length=36)]

# ---- model contracts ----------------------------------------------------------------------------


class DraftedQuestion(BaseModel):
    refs: list[str] = Field(description="The issue refs this question covers (usually one).")
    question: str


class QuestionBatch(BaseModel):
    questions: list[DraftedQuestion]


class IssueOutcome(BaseModel):
    ref: str
    resolved: bool = Field(description="True if the answer settles this issue.")
    follow_up: str = Field(description="One short question if not settled, else empty.")


class SectionRewrite(BaseModel):
    markdown: str = Field(description="The complete new body of the section, no heading.")
    outcomes: list[IssueOutcome]

    @model_validator(mode="after")
    def _keeps_content(self) -> "SectionRewrite":
        # An empty rewrite would wipe the section; rejected output gets one repair retry.
        if not self.markdown.strip():
            raise ValueError("markdown must not be empty")
        return self


# ---- API ----------------------------------------------------------------------------------------


class InterviewQuestion(BaseModel):
    group_id: str  # answer every issue of a question together
    question: str
    issues: list[IssueRead]


class InterviewBatch(BaseModel):
    questions: list[InterviewQuestion]  # empty = nothing left to ask
    open_total: int


class AnswerItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issue_ids: list[IssueId] = Field(min_length=1, max_length=MAX_BATCH)
    answer: AnswerText


class InterviewSubmit(BaseModel):
    """Answers and skips for questions of the current batch. Unanswered questions stay open."""

    model_config = ConfigDict(extra="forbid")

    answers: list[AnswerItem] = Field(default_factory=list, max_length=MAX_BATCH)
    skip_issue_ids: list[IssueId] = Field(default_factory=list, max_length=MAX_BATCH)

    @model_validator(mode="after")
    def _one_use_per_issue(self) -> "InterviewSubmit":
        ids = [issue_id for item in self.answers for issue_id in item.issue_ids]
        ids += self.skip_issue_ids
        if not ids:
            raise ValueError("Answer or skip at least one question.")
        if len(ids) != len(set(ids)):
            raise ValueError("Each issue may be answered or skipped only once.")
        return self


class SectionChange(BaseModel):
    section: str
    before: str
    after: str


class InterviewResult(BaseModel):
    changes: list[SectionChange]
    resolved_issue_ids: list[str]
    follow_up_issue_ids: list[str]  # still open, with a new question
    skipped_issue_ids: list[str]
    open_total: int
