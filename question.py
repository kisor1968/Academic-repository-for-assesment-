import streamlit as st

st.set_page_config(page_title="Departmental Assessment Portal", page_icon="🎓", layout="centered")

from portal.app import main

if __name__ == "__main__":
    main()
