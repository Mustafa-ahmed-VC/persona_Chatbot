import streamlit as st
from api_client import PERSONA_PICKER_LIMIT, ApiError, get_client

st.set_page_config(page_title="Personas · Persona Studio", layout="wide")
st.title("Personas")

with st.form("create_persona", clear_on_submit=True):
    st.subheader("New persona")
    name = st.text_input("Name", max_chars=80)
    description = st.text_area("Description", max_chars=2000, height=80)
    if st.form_submit_button("Create", type="primary"):
        if not name.strip():
            st.error("Name is required.")
        else:
            try:
                created = get_client().create_persona(name, description)
            except ApiError as exc:
                st.error(exc.describe())
            else:
                st.session_state["persona_id"] = created["id"]
                st.toast(f"Created '{created['name']}'.")
                st.rerun()

try:
    page = get_client().list_personas()
except ApiError as exc:
    st.error(exc.describe())
    st.stop()

st.subheader(f"All personas ({page['total']})")
if page["total"] > PERSONA_PICKER_LIMIT:
    st.caption(f"Showing the first {PERSONA_PICKER_LIMIT}.")
if not page["items"]:
    st.info("No personas yet. Create one above.")

for persona in page["items"]:
    live = f"v{persona['active_version_no']} live" if persona["active_version_no"] else "not live"
    with st.expander(f"{persona['name']} · {live}"):
        if st.button("Open in Studio", key=f"open-{persona['id']}"):
            st.session_state["persona_id"] = persona["id"]
            st.switch_page("pages/3_Studio.py")

        with st.form(f"edit-{persona['id']}"):
            new_name = st.text_input("Name", value=persona["name"], max_chars=80)
            new_description = st.text_area(
                "Description", value=persona["description"], max_chars=2000, height=80
            )
            if st.form_submit_button("Save"):
                try:
                    get_client().update_persona(persona["id"], new_name, new_description)
                except ApiError as exc:
                    st.error(exc.describe())
                else:
                    st.toast("Saved.")
                    st.rerun()

        confirm = st.checkbox(
            "I understand this deletes the persona, its versions and its documents.",
            key=f"confirm-{persona['id']}",
        )
        if st.button("Delete", key=f"delete-{persona['id']}", disabled=not confirm):
            try:
                get_client().delete_persona(persona["id"])
            except ApiError as exc:
                st.error(exc.describe())
            else:
                if st.session_state.get("persona_id") == persona["id"]:
                    del st.session_state["persona_id"]
                st.toast(f"Deleted '{persona['name']}'.")
                st.rerun()
