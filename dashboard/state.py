"""The API client for this browser session. A test (or the app) may put its own client in session_state["client"]."""
import os

import streamlit as st

from dashboard.api_client import ApiClient


def client() -> ApiClient:
    if "client" not in st.session_state:
        key = os.environ.get("API_KEY", "")
        if not key:
            try:  # running from the repo: the same .env the API reads
                from config import get_settings

                key = get_settings().api_key.get_secret_value()
            except Exception:  # noqa: BLE001 - no .env: the sidebar asks for the key
                key = ""
        st.session_state.api_key = st.session_state.get("api_key") or key
        st.session_state.client = ApiClient(os.environ.get("DASHBOARD_API_URL", "http://localhost:8000"),
                                            st.session_state.api_key)
    c: ApiClient = st.session_state.client
    return c
