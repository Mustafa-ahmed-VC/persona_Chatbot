"""Entry point: builds the sidebar menu. The Interview page is listed only while the backend
has it switched on (INTERVIEW_ENABLED), so a switched-off feature doesn't show up at all."""

import streamlit as st
from features import interview_enabled

st.set_page_config(page_title="Persona Studio", layout="wide")
pages = [
    st.Page("overview.py", title="Home", icon="🏠", default=True),
    st.Page("pages/1_Personas.py", title="Personas", icon="👤"),
    st.Page("pages/2_Documents.py", title="Documents", icon="📄"),
    st.Page("pages/3_Studio.py", title="Studio", icon="🛠️"),
    st.Page("pages/5_Chat.py", title="Chat", icon="💬"),
]
if interview_enabled():
    pages.insert(4, st.Page("pages/4_Interview.py", title="Interview", icon="🎤"))
st.navigation(pages).run()
