from typing import Any

import streamlit as st
from api_client import ApiError, get_client
from features import interview_enabled
from persona_picker import pick_persona

ISSUE_ICONS = {"conflict": "⚔️", "gap": "🕳️", "vague": "🌫️"}
MAX_ANSWER_CHARS = 4000
ANSWER_HEIGHT = 110
RESULT_KEY = "interview_result"  # last submit's outcome, shown after the rerun

st.set_page_config(page_title="Interview · Persona Studio", layout="wide")
st.title("Interview")
st.caption(
    "Settle what auto-draft couldn't: conflicts, gaps and vague points. Answer as the person, "
    "in your own words. Each answer rewrites the affected part of the draft."
)

if not interview_enabled():
    st.info(
        "Interview mode is switched off. Turn it on with INTERVIEW_ENABLED=true in .env and "
        "restart the backend; the next auto-draft will then list open issues again."
    )
    st.stop()

persona = pick_persona()
persona_id = persona["id"]

if persona["draft_status"] == "running":
    st.info("⚙️ Auto-draft is running. Its new issues will appear here when it finishes.")
    st.stop()
if not persona["draft_editable"]:
    st.info("The interview works on a generated draft. Upload documents and generate one first.")
    st.page_link("pages/2_Documents.py", label="Go to Documents", icon="📄")
    st.stop()


def _render_result(result: dict[str, Any]) -> None:
    counts = [
        (len(result["resolved_issue_ids"]), "resolved"),
        (len(result["follow_up_issue_ids"]), "need a follow-up"),
        (len(result["skipped_issue_ids"]), "skipped"),
    ]
    st.success("Saved: " + ", ".join(f"{n} {label}" for n, label in counts if n) + ".")
    if result["follow_up_issue_ids"]:
        st.info("Some answers left the issue open; a short follow-up question is below.")
    for change in result["changes"]:
        with st.expander(f"✏️ {change['section']} updated", expanded=True):
            before, after = st.columns(2)
            before.caption("Before")
            before.markdown(change["before"] or "_(empty)_")
            after.caption("After")
            after.markdown(change["after"])


def _render_why(issues: list[dict[str, Any]]) -> None:
    with st.expander("Why this is asked"):
        for issue in issues:
            st.markdown(f"{ISSUE_ICONS.get(issue['type'], '•')} **{issue['section']}**")
            st.write(issue["description"])
            for evidence in issue["evidence"]:
                st.markdown(f"> {' '.join(evidence['quote'].split())}")
                st.caption(f"— {evidence['filename']}")
            for exchange in issue["exchanges"]:
                st.caption(f"Earlier: {exchange['question']} → {exchange['answer']}")


result = st.session_state.pop(RESULT_KEY, None)
if result and result["persona_id"] == persona_id:
    _render_result(result)

try:
    with st.spinner("Preparing questions…"):
        batch = get_client().interview_next(persona_id)
except ApiError as exc:
    st.error(exc.describe())
    st.stop()

if not batch["questions"]:
    st.success("🎉 No open issues. Review the draft and publish it in Studio.")
    st.page_link("pages/3_Studio.py", label="Open Studio", icon="✏️")
    st.stop()

st.caption(
    f"{batch['open_total']} open issue(s). Answer any of these, skip what doesn't apply, and "
    "leave the rest for later."
)

# Keyed by the batch: a new batch gets a fresh form, unanswered text survives a failed submit.
with st.form("interview-" + "-".join(q["group_id"] for q in batch["questions"])):
    entries: list[tuple[dict[str, Any], str, bool]] = []
    for number, question in enumerate(batch["questions"], 1):
        st.markdown(f"**{number}. {question['question']}**")
        st.caption(
            " · ".join(
                f"{ISSUE_ICONS.get(issue['type'], '•')} {issue['type']} in {issue['section']}"
                for issue in question["issues"]
            )
        )
        _render_why(question["issues"])
        answer = st.text_area(
            f"Answer {number}",
            key=f"answer-{question['group_id']}",
            max_chars=MAX_ANSWER_CHARS,
            height=ANSWER_HEIGHT,
            placeholder="Your answer, in your own words…",
            label_visibility="collapsed",
        )
        skip = st.checkbox(
            "Skip (doesn't apply / don't want to answer)", key=f"skip-{question['group_id']}"
        )
        entries.append((question, answer, skip))
        st.divider()
    submitted = st.form_submit_button("Submit answers", type="primary")

if submitted:
    answers = [
        {"issue_ids": [issue["id"] for issue in question["issues"]], "answer": answer.strip()}
        for question, answer, skip in entries
        if answer.strip() and not skip
    ]
    skips = [issue["id"] for question, _, skip in entries if skip for issue in question["issues"]]
    if not answers and not skips:
        st.warning("Write an answer or tick Skip on at least one question.")
    else:
        try:
            with st.spinner("Updating the draft…"):
                outcome = get_client().submit_interview(persona_id, answers, skips)
        except ApiError as exc:
            # No rerun: the typed answers stay in the form.
            st.error(exc.describe())
        else:
            st.session_state[RESULT_KEY] = {"persona_id": persona_id, **outcome}
            st.rerun()
