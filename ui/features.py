"""Backend feature switches, cached briefly so the menu and every page agree with each other."""

import streamlit as st
from api_client import ApiError, get_client

FEATURE_CHECK_SECONDS = 30  # how soon the UI notices INTERVIEW_ENABLED changed


@st.cache_data(ttl=FEATURE_CHECK_SECONDS, show_spinner=False)
def interview_enabled() -> bool:
    try:
        return get_client().interview_enabled()
    except ApiError:
        return False  # backend unreachable: the pages show that error themselves
