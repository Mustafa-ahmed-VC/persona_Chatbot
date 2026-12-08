import streamlit as st
from api_client import ApiError, get_client
from features import interview_enabled

st.title("Persona Studio")
st.caption("Build chatbots that think and talk like a specific person.")

try:
    health = get_client().health()
except ApiError as exc:
    st.error(exc.message)
else:
    if health["status"] == "ok":
        st.success(f"Backend is up (v{health['version']}, {health['environment']}).")
    else:
        st.warning(f"Backend is degraded: {health['checks']}")

st.page_link("pages/1_Personas.py", label="Personas: create, rename, delete", icon="👤")
st.page_link("pages/2_Documents.py", label="Documents: upload, then generate the draft", icon="📄")
st.page_link("pages/3_Studio.py", label="Studio: review, edit, publish, roll back", icon="🛠️")
if interview_enabled():
    st.page_link("pages/4_Interview.py", label="Interview: resolve open issues", icon="🎤")
st.page_link("pages/5_Chat.py", label="Chat: talk to a published persona", icon="💬")
