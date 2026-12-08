from typing import Any

import streamlit as st
from api_client import DOCUMENT_LIST_LIMIT, ApiError, get_client
from persona_picker import pick_persona

ACCEPTED_TYPES = ["pdf", "docx", "txt", "md"]
BUSY_STATUSES = {"pending", "processing"}
STATUS_LABELS = {
    "pending": "⏳ queued",
    "processing": "⚙️ processing",
    "ready": "🟢 ready",
    "failed": "🔴 failed",
}
POLL_SECONDS = 2
POLLING_KEY = "documents_polling"
UPLOAD_ERRORS_KEY = "documents_upload_errors"
# Personas whose draft has content the API refused to replace without confirmation.
REPLACE_CONFIRM_KEY = "documents_replace_confirm"

st.set_page_config(page_title="Documents · Persona Studio", layout="wide")
st.title("Documents")
st.caption("Source material the persona is built from and answers with.")

persona = pick_persona()
persona_id = persona["id"]


def _size(num_bytes: int) -> str:
    if num_bytes < 1024 * 1024:
        return f"{max(num_bytes // 1024, 1)} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


# ---- upload ---------------------------------------------------------------------------------
with st.form("upload", clear_on_submit=True):
    files = st.file_uploader(
        "Add documents (PDF, DOCX, TXT, MD)", type=ACCEPTED_TYPES, accept_multiple_files=True
    )
    submitted = st.form_submit_button("Upload", type="primary")

if submitted:
    errors: list[str] = []
    if not files:
        errors.append("Choose at least one file.")
    uploaded = 0
    with st.spinner("Uploading…"):
        for upload in files or []:
            try:
                get_client().upload_document(persona_id, upload.name, upload.getvalue())
            except ApiError as exc:
                errors.append(f"`{upload.name}`: {exc.describe()}")
            else:
                uploaded += 1
    # Kept in session state: the list below triggers a rerun when processing finishes.
    st.session_state[UPLOAD_ERRORS_KEY] = {"persona_id": persona_id, "errors": errors}
    if uploaded:
        st.session_state[POLLING_KEY] = True
        st.toast(f"Uploaded {uploaded} file(s). Processing…")

upload_errors = st.session_state.get(UPLOAD_ERRORS_KEY)
if upload_errors and upload_errors["persona_id"] == persona_id:
    for message in upload_errors["errors"]:
        st.error(message)


# ---- list -----------------------------------------------------------------------------------
def _render_document(document: dict[str, Any]) -> None:
    name, state, info, action = st.columns([5, 1.5, 2, 1])
    name.text(document["filename"])
    state.write(STATUS_LABELS.get(document["status"], document["status"]))
    details = _size(document["size_bytes"])
    if document["status"] == "ready":
        details += f" · {document['chunk_count']} chunks"
    info.caption(details)
    with action.popover("Delete"):
        st.write("Delete this document and its search index?")
        if st.button("Delete", key=f"delete-{document['id']}", type="primary"):
            try:
                get_client().delete_document(persona_id, document["id"])
            except ApiError as exc:
                st.error(exc.describe())
            else:
                st.toast("Document deleted.")
                st.rerun(scope="fragment")
    if document["status"] == "failed":
        st.caption(f"↳ {document['error']}")


def _asks_for_overwrite(error: ApiError) -> bool:
    return error.status_code == 409 and any(
        isinstance(detail, dict) and detail.get("field") == "overwrite" for detail in error.details
    )


def _render_auto_draft(persona: dict[str, Any], documents: list[dict[str, Any]]) -> None:
    st.subheader("Auto-draft")
    st.caption(
        "Reads every ready document and drafts the Soul, Style, Traits and Examples, plus a "
        "list of gaps, vague points and conflicts to resolve. Parts already read are "
        "remembered, so regenerating only reads new documents."
    )
    if persona["draft_status"] == "running":
        progress = persona["draft_progress"] or "Drafting…"
        st.info(f"⚙️ {progress}. You can leave this page.")
        return
    if persona["draft_status"] == "failed":
        st.error(f"The last auto-draft failed: {persona['draft_error']}")
    elif persona["drafted_at"]:
        st.success("Draft ready. Review and edit it in Studio.")
        for warning in persona["draft_warnings"]:
            st.warning(f"{warning} The draft was made without it; regenerate to retry it.")
        st.page_link("pages/3_Studio.py", label="Open Studio", icon="✏️")

    ready = any(document["status"] == "ready" for document in documents)
    busy = any(document["status"] in BUSY_STATUSES for document in documents)
    replaces = bool(persona["drafted_at"] or persona["active_version_id"]) or (
        persona_id in st.session_state.get(REPLACE_CONFIRM_KEY, set())
    )
    confirmed = (
        st.checkbox(
            "Replace the current draft (the live version is not affected)",
            key=f"replace-{persona_id}",
        )
        if replaces
        else True
    )
    if not ready:
        st.caption("Needs at least one ready document.")
    elif busy:
        st.caption("Wait until every document has finished processing.")
    label = "Regenerate draft" if persona["drafted_at"] else "Generate draft"
    if st.button(
        label,
        type="primary",
        disabled=not ready or busy or not confirmed,
        key=f"generate-{persona_id}",
    ):
        try:
            get_client().generate_draft(persona_id, overwrite=replaces)
        except ApiError as exc:
            if _asks_for_overwrite(exc):  # the draft has content: show the confirm box
                st.session_state.setdefault(REPLACE_CONFIRM_KEY, set()).add(persona_id)
                st.rerun(scope="fragment")
            st.error(exc.describe())
        else:
            st.session_state[POLLING_KEY] = True
            st.toast("Auto-draft started.")
            st.rerun()


def documents_panel() -> None:
    try:
        page = get_client().list_documents(persona_id)
        current = get_client().get_persona(persona_id)
    except ApiError as exc:
        st.error(exc.describe())
        return

    st.subheader(f"Uploaded ({page['total']})")
    if page["total"] > DOCUMENT_LIST_LIMIT:
        st.caption(f"Showing the newest {DOCUMENT_LIST_LIMIT}.")
    if not page["items"]:
        st.info("No documents yet. Upload PDF, DOCX, TXT or MD files above.")
    for document in page["items"]:
        _render_document(document)

    st.divider()
    _render_auto_draft(current, page["items"])

    # Poll only while something is processing; a change re-creates the fragment.
    busy = current["draft_status"] == "running" or any(
        document["status"] in BUSY_STATUSES for document in page["items"]
    )
    if busy != st.session_state.get(POLLING_KEY, False):
        st.session_state[POLLING_KEY] = busy
        st.rerun()


st.fragment(
    documents_panel, run_every=POLL_SECONDS if st.session_state.get(POLLING_KEY) else None
)()
