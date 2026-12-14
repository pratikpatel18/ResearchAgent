"""Internal documents: upload, list, delete (F, Phase 12 API)."""
import streamlit as st

from dashboard.api_client import ApiError
from dashboard.helpers import esc
from dashboard.state import client

api = client()
st.title("Internal documents")
st.caption("Runs search these alongside the web and cite them as internal sources.")

with st.form("upload", clear_on_submit=True):
    files = st.file_uploader("Files (.txt, .md, text .pdf, .docx)", type=["txt", "md", "pdf", "docx"],
                             accept_multiple_files=True)
    dtype = st.selectbox("Document type", ["competitor_brief", "policy", "report", "other"], index=3)
    if st.form_submit_button("Upload", type="primary") and files:
        for f in files:
            try:
                out = api.upload(f.name, f.getvalue(), dtype)
                st.success(f"{esc(f.name)}: {out['num_chunks']} chunks")
            except ApiError as e:
                st.error(f"{esc(f.name)}: {esc(e.message)}")

docs = api.documents(limit=100)["items"]
if not docs:
    st.info("No documents yet.")
for d in docs:
    c1, c2 = st.columns([5, 1])
    c1.markdown(f"**{esc(d['title'])}** · {esc(d['doc_type'])} · {d['num_chunks']} chunks · {(d['ingested_at'] or '')[:10]}")
    if c2.button("Delete", key=f"del-{d['document_id']}"):
        api.delete_document(d["document_id"])
        st.rerun()
