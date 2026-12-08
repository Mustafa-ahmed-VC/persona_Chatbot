from collections.abc import Iterator
from typing import Any

import streamlit as st
from api_client import CONVERSATION_LIST_LIMIT, MESSAGE_LIST_LIMIT, ApiError, get_client
from persona_picker import pick_persona

MAX_MESSAGE_CHARS = 8000
CONVERSATIONS_KEY = "chat_conversation_by_persona"  # persona_id -> open conversation_id
FLASH_KEY = "chat_flash"

st.set_page_config(page_title="Chat · Persona Studio", layout="wide")
st.title("Chat")

persona = pick_persona()
persona_id = persona["id"]
if not persona["active_version_no"]:
    st.info("This persona isn't published yet. Publish a version in Studio to chat with it.")
    st.page_link("pages/3_Studio.py", label="Open Studio", icon="🛠️")
    st.stop()
st.caption(f"Talking to **v{persona['active_version_no']}** (the live version).")

open_conversations: dict[str, str | None] = st.session_state.setdefault(CONVERSATIONS_KEY, {})


def _open(conversation_id: str | None) -> None:
    open_conversations[persona_id] = conversation_id


def _sources_caption(sources: list[dict[str, Any]]) -> None:
    if sources:
        listed = " · ".join(
            f"{s['filename']} (#{s['chunk_index']}, {s['score']:.2f})" for s in sources
        )
        st.caption(f"Sources: {listed}")


# ---- sidebar: conversations -------------------------------------------------------------------
with st.sidebar:
    st.subheader("Conversations")
    if st.button("➕ New conversation", width="stretch"):
        _open(None)
        st.rerun()
    try:
        conversations = get_client().list_conversations(persona_id)
    except ApiError as exc:
        st.error(exc.describe())
        conversations = {"items": [], "total": 0}
    current_id = open_conversations.get(persona_id)
    if current_id not in {c["id"] for c in conversations["items"]}:
        current_id = None  # deleted elsewhere, or belongs to another persona
        _open(None)
    for conversation in conversations["items"]:
        if st.button(
            conversation["title"],
            key=f"conversation-{conversation['id']}",
            type="primary" if conversation["id"] == current_id else "secondary",
            width="stretch",
        ):
            _open(conversation["id"])
            st.rerun()
    if conversations["total"] > CONVERSATION_LIST_LIMIT:
        st.caption(f"Showing the {CONVERSATION_LIST_LIMIT} most recent.")
    if current_id:
        with st.popover("Delete this conversation", width="stretch"):
            st.write("Delete this conversation and all its messages?")
            if st.button("Delete", type="primary", key="delete-conversation"):
                try:
                    get_client().delete_conversation(current_id)
                except ApiError as exc:
                    st.error(exc.describe())
                else:
                    _open(None)
                    st.rerun()

# ---- history ----------------------------------------------------------------------------------
messages: list[dict[str, Any]] = []
if current_id:
    try:
        page = get_client().list_messages(current_id)
    except ApiError as exc:
        st.error(exc.describe())
        st.stop()
    messages = list(reversed(page["items"]))
    if page["total"] > MESSAGE_LIST_LIMIT:
        st.caption(f"Showing the latest {MESSAGE_LIST_LIMIT} messages.")

for message in messages:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])
        _sources_caption(message["sources"])

if flash := st.session_state.pop(FLASH_KEY, None):
    st.error(flash)

unanswered = messages[-1]["content"] if messages and messages[-1]["role"] == "user" else None
retry = False
if unanswered is not None:
    st.warning("This message has no answer yet.")
    retry = st.button("Retry", type="primary")

# ---- send -------------------------------------------------------------------------------------
typed = st.chat_input(f"Message {persona['name']}", max_chars=MAX_MESSAGE_CHARS)
prompt = unanswered if retry else typed

if prompt and prompt.strip():
    if not retry:
        with st.chat_message("user"):
            st.markdown(prompt)
    outcome: dict[str, Any] = {}

    def _tokens() -> Iterator[str]:
        for event in get_client().stream_chat(persona_id, prompt, current_id):
            name, data = event["event"], event["data"]
            if name == "start":
                _open(data["conversation_id"])
            elif name == "token":
                yield data["text"]
            elif name in ("done", "error"):
                outcome[name] = data

    with st.chat_message("assistant"):
        try:
            st.write_stream(_tokens())
        except ApiError as exc:
            outcome["error"] = {"message": exc.describe()}
    if "error" in outcome:
        # The question is saved; after the rerun it shows as unanswered with a Retry button.
        st.session_state[FLASH_KEY] = outcome["error"]["message"]
    st.rerun()
