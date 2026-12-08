from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

MAX_MARKDOWN_CHARS = 50_000

PersonaName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
Markdown = Annotated[str, Field(max_length=MAX_MARKDOWN_CHARS)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
Dial = Annotated[int, Field(ge=1, le=5)]


class Traits(BaseModel):
    """Personality dials (1-5). All fields required, so a partial object can't silently reset
    the dials it leaves out."""

    model_config = ConfigDict(extra="forbid")

    formality: Dial
    directness: Dial
    humor: Dial
    verbosity: Dial
    warmth: Dial
    certainty: Dial
    pushback: bool
    use_examples: bool


DEFAULT_TRAITS = Traits(
    formality=3,
    directness=3,
    humor=3,
    verbosity=3,
    warmth=3,
    certainty=3,
    pushback=False,
    use_examples=True,
)


class PersonaCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: PersonaName
    description: Description = ""


class PersonaUpdate(BaseModel):
    """Partial update; omitted or null fields are left unchanged."""

    model_config = ConfigDict(extra="forbid")

    name: PersonaName | None = None
    description: Description | None = None


class PersonaRead(BaseModel):
    id: str
    name: str
    description: str
    active_version_id: str | None
    active_version_no: int | None
    draft_status: str  # idle | running | failed
    draft_error: str
    drafted_at: datetime | None
    draft_progress: str  # while running: what auto-draft is doing now
    draft_warnings: list[str]  # parts the last auto-draft skipped
    # False until the first auto-draft (or a published version) exists, and while one runs.
    draft_editable: bool
    created_at: datetime
    updated_at: datetime


class DraftUpdate(BaseModel):
    """Partial draft edit. `revision` must equal the draft's current revision (from GET), so
    an edit made in another tab is never silently overwritten."""

    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    soul_md: Markdown | None = None
    style_md: Markdown | None = None
    traits: Traits | None = None
    good_examples_md: Markdown | None = None
    bad_examples_md: Markdown | None = None
    note: Note | None = None


class VersionSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    version_no: int | None
    status: str
    note: str
    created_at: datetime
    updated_at: datetime


class VersionRead(VersionSummary):
    persona_id: str
    soul_md: str
    style_md: str
    traits: Traits
    good_examples_md: str
    bad_examples_md: str
    revision: int
