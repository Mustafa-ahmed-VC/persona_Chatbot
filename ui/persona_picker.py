"""Persona selector shared by every page; the choice is kept across pages in session state."""

from typing import Any

import streamlit as st
from api_client import ApiError, get_client

SELECTED_PERSONA_KEY = "persona_id"


def pick_persona() -> dict[str, Any]:
    """Render the selector and return the chosen persona. Stops the page if there is none."""
    try:
        personas = get_client().list_personas()["items"]
    except ApiError as exc:
        st.error(exc.describe())
        st.stop()

    if not personas:
        st.info("No personas yet.")
        st.page_link("pages/1_Personas.py", label="Create one on the Personas page", icon="👤")
        st.stop()

    by_id = {persona["id"]: persona for persona in personas}
    ids = list(by_id)
    selected = st.session_state.get(SELECTED_PERSONA_KEY)
    persona_id = st.selectbox(
        "Persona",
        ids,
        index=ids.index(selected) if selected in by_id else 0,
        format_func=lambda pid: by_id[pid]["name"],
    )
    st.session_state[SELECTED_PERSONA_KEY] = persona_id
    return by_id[persona_id]
