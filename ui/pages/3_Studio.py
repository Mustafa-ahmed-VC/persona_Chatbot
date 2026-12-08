import re
from typing import Any

import streamlit as st
from api_client import ApiError, get_client
from features import interview_enabled
from persona_picker import pick_persona

MARKDOWN_FIELDS = {
    "soul_md": ("Soul", "Who they are: worldview, opinions, reasoning, influences, boundaries."),
    "style_md": ("Style", "How they talk: voice, phrases used and avoided, rhetorical moves."),
    "good_examples_md": (
        "Good examples",
        "Question → answer pairs that sound exactly right: real ones from the documents first.",
    ),
    "bad_examples_md": (
        "Bad examples",
        "Question → answer pairs this persona must NOT sound like.",
    ),
}
TRAIT_DIALS = {
    "formality": ("casual, slang ok", "formal, precise"),
    "directness": ("diplomatic, softened", "blunt, no hedging"),
    "humor": ("serious", "playful, witty"),
    "verbosity": ("very short answers", "long, exploratory"),
    "warmth": ("detached, analytical", "warm, empathetic"),
    "certainty": ("exploratory, tentative", "confident, opinionated"),
}
TRAIT_SWITCHES = {
    "pushback": "Pushes back when the user is wrong",
    "use_examples": "Prefers stories, analogies and examples",
}
EDITOR_HEIGHT = 420
MAX_MARKDOWN_CHARS = 50_000
FLASH_KEY = "studio_flash"
ISSUE_ICONS = {"conflict": "⚔️", "gap": "🕳️", "vague": "🌫️"}
ISSUE_TITLE_CHARS = 90
NOT_COVERED = "_Not covered by the documents yet._"
PREVIEW_COLUMNS = 2
_SECTION_HEADING = re.compile(r"^## +(.+?)[ \t]*$", re.MULTILINE)
_NEXT_PAIR = re.compile(r"\n\s*\n(?=\*\*Q:\*\*)")
_PAIR = re.compile(
    r"\*\*Q:\*\*\s*(?P<q>.*?)\s*\n\*\*A:\*\*\s*(?P<a>.*?)"
    r"(?:\s*\n_From documents: (?P<source>[^\n]*)_)?"
    r"(?:\s*\n\*\*Why it's wrong:\*\*\s*(?P<why>.*))?$",
    re.DOTALL,
)

st.set_page_config(page_title="Studio · Persona Studio", layout="wide")
st.title("Studio")


# ---- formatted preview ----------------------------------------------------------------------
def _render_sections(markdown: str) -> None:
    """`## Heading` sections as cards in a grid; text outside sections is shown first."""
    parts = _SECTION_HEADING.split(markdown.strip())
    if parts[0].strip():
        st.markdown(parts[0])
    sections = list(zip(parts[1::2], parts[2::2], strict=True))
    if not sections and not parts[0].strip():
        st.info("Empty.")
    for row in range(0, len(sections), PREVIEW_COLUMNS):
        for column, (title, body) in zip(
            st.columns(PREVIEW_COLUMNS), sections[row : row + PREVIEW_COLUMNS], strict=False
        ):
            with column.container(border=True):
                st.markdown(f"#### {title}")
                body = body.strip()
                if body and body != NOT_COVERED:
                    st.markdown(body)
                else:
                    st.caption("Not covered by the documents yet.")


def _render_examples(markdown: str, bad: bool) -> None:
    """Q/A pairs as cards; anything not in the Q/A shape is shown as written."""
    pairs = [chunk.strip() for chunk in _NEXT_PAIR.split(markdown.strip()) if chunk.strip()]
    if not pairs:
        st.info("No examples yet.")
    for pair in pairs:
        with st.container(border=True):
            match = _PAIR.match(pair)
            if match is None:
                st.markdown(pair)
                continue
            st.markdown(f"**{match['q']}**")
            st.markdown(f"{'❌' if bad else '✅'} {match['a']}")
            if match["source"]:
                st.caption(f"📄 Real answer from the documents · {match['source']}")
            if match["why"]:
                st.caption(f"Why it's wrong: {match['why']}")


def _render_traits(traits: dict[str, Any]) -> None:
    for trait, (low, high) in TRAIT_DIALS.items():
        value = int(traits[trait])
        label, bar = st.columns([1, 4])
        label.markdown(f"**{trait.capitalize()}**")
        bar.progress(value / 5, text=f"{value}/5 · 1 = {low}, 5 = {high}")
    for trait, text in TRAIT_SWITCHES.items():
        st.markdown(f"{'✅' if traits[trait] else '⬜'} {text}")


# Messages that must survive an st.rerun() (st.toast does on its own; errors don't).
if flash := st.session_state.pop(FLASH_KEY, None):
    st.error(flash)

persona = pick_persona()
persona_id = persona["id"]
if persona["active_version_no"]:
    st.caption(f"Live version: **v{persona['active_version_no']}**")
else:
    st.caption("Not published yet. Chat needs a published version.")

if persona["draft_status"] == "running":
    st.info("⚙️ Auto-draft is running. The draft is locked until it finishes.")
    st.page_link("pages/2_Documents.py", label="See progress on the Documents page", icon="📄")
    st.stop()
for warning in persona["draft_warnings"]:
    st.warning(f"Auto-draft: {warning} The draft was made without it.")
if not persona["draft_editable"]:
    st.info("Start from the documents: upload them, then generate a draft. You can edit it here.")
    st.page_link("pages/2_Documents.py", label="Go to Documents", icon="📄")
    st.stop()

try:
    draft = get_client().get_draft(persona_id)
    history = get_client().list_versions(persona_id)
    issues = get_client().list_issues(persona_id, status="open") if interview_enabled() else None
except ApiError as exc:
    st.error(exc.describe())
    st.stop()


def _publish() -> None:
    try:
        published = get_client().publish(persona_id)
    except ApiError as exc:
        st.session_state[FLASH_KEY] = f"Not published. {exc.describe()}"
    else:
        st.toast(f"Published v{published['version_no']}.")
    st.rerun()


heading, switch = st.columns([3, 1])
heading.subheader("Draft")
editing = switch.toggle("✏️ Edit draft", key=f"editing-{persona_id}")

# ---- preview (default) ----------------------------------------------------------------------
if not editing:
    if draft["note"]:
        st.caption(f"Version note: {draft['note']}")
    tabs = st.tabs([label for label, _ in MARKDOWN_FIELDS.values()] + ["Traits"])
    for tab, (field, (_, help_text)) in zip(tabs, MARKDOWN_FIELDS.items(), strict=False):
        with tab:
            st.caption(help_text)
            if field in ("good_examples_md", "bad_examples_md"):
                _render_examples(draft[field], bad=field == "bad_examples_md")
            else:
                _render_sections(draft[field])
    with tabs[-1]:
        _render_traits(draft["traits"])
    if st.button("Publish this draft", type="primary"):
        _publish()


# ---- editor (Edit draft switched on) --------------------------------------------------------
def _render_editor() -> None:
    # The form key includes the revision, so after a save the widgets reload the server's values.
    with st.form(f"draft-{draft['id']}-{draft['revision']}"):
        note = st.text_input(
            "Version note",
            value=draft["note"],
            max_chars=500,
            help="Short label for the version history, e.g. 'blunter tone'.",
        )
        tabs = st.tabs([label for label, _ in MARKDOWN_FIELDS.values()] + ["Traits"])
        texts: dict[str, str] = {}
        for tab, (field, (label, help_text)) in zip(tabs, MARKDOWN_FIELDS.items(), strict=False):
            with tab:
                st.caption(help_text)
                texts[field] = st.text_area(
                    label,
                    value=draft[field],
                    height=EDITOR_HEIGHT,
                    max_chars=MAX_MARKDOWN_CHARS,
                    label_visibility="collapsed",
                )
        traits: dict[str, int | bool] = {}
        with tabs[-1]:
            for trait, (low, high) in TRAIT_DIALS.items():
                traits[trait] = st.slider(
                    trait.capitalize(),
                    1,
                    5,
                    value=draft["traits"][trait],
                    help=f"1 = {low} · 5 = {high}",
                )
            for trait, label in TRAIT_SWITCHES.items():
                traits[trait] = st.toggle(label, value=draft["traits"][trait])

        left, right = st.columns(2)
        save = left.form_submit_button("Save draft")
        save_and_publish = right.form_submit_button("Save & publish", type="primary")

    if not (save or save_and_publish):
        return
    try:
        get_client().update_draft(persona_id, draft["revision"], note=note, traits=traits, **texts)
    except ApiError as exc:
        # Not rerunning keeps the unsaved text in the editor, so nothing typed is lost.
        st.error(exc.describe())
        if exc.status_code == 409:
            st.caption("Copy anything you want to keep, then reload to get the latest draft.")
            st.button("Reload draft")
        return
    if save_and_publish:
        _publish()
    st.toast("Draft saved.")
    st.rerun()


if editing:
    _render_editor()

# ---- issues (only when the interview is switched on) -----------------------------------------
if issues is not None:
    st.subheader(f"Open issues ({issues['total']})")
    if not issues["items"]:
        st.caption("No open issues.")
    else:
        st.caption("Found by auto-draft: conflicts first, then gaps, then vague points.")
        st.page_link("pages/4_Interview.py", label="Resolve them in the Interview", icon="💬")
for issue in issues["items"] if issues else []:
    summary = issue["description"].replace("\n", " ")
    if len(summary) > ISSUE_TITLE_CHARS:
        summary = summary[: ISSUE_TITLE_CHARS - 1] + "…"
    icon = ISSUE_ICONS.get(issue["type"], "•")
    with st.expander(f"{icon} {issue['type']} · {issue['section']} — {summary}"):
        st.write(issue["description"])
        for evidence in issue["evidence"]:
            st.markdown(f"> {' '.join(evidence['quote'].split())}")
            st.caption(f"— {evidence['filename']}")

# ---- version history ------------------------------------------------------------------------
st.subheader("Version history")
if not history["items"]:
    st.caption("Nothing published yet.")
for version in history["items"]:
    number, status, note_cell, action = st.columns([1, 1.2, 5, 2])
    number.markdown(f"**v{version['version_no']}**")
    status.markdown("🟢 live" if version["status"] == "published" else "archived")
    note_cell.write(version["note"] or "—")
    if version["status"] == "archived" and action.button(
        f"Roll back to v{version['version_no']}", key=f"rollback-{version['id']}"
    ):
        try:
            get_client().rollback(persona_id, version["id"])
        except ApiError as exc:
            st.session_state[FLASH_KEY] = exc.describe()
        else:
            st.toast(f"v{version['version_no']} is live again. Your draft is unchanged.")
        st.rerun()
