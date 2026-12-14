"""/documents against the real Postgres, embedder and FAISS (no LLM). Each test removes the documents it created."""
import io
import json
import uuid

import numpy as np
import pytest
from sqlalchemy import text

from tests.integration.conftest import is_envelope

BODY = ("Acme Analytics internal pricing memo. The Acme Pro plan will cost $64 per seat per month from March 2026. "
        "The Acme Team plan stays at $29 per seat per month. ") * 30  # long enough for several 250-token chunks


def text_pdf(line: str) -> bytes:
    """A one-page PDF with a real text layer, written by hand (no PDF writer library is installed)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({line}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
             b"/Resources << /Font << /F1 5 0 R >> >> >>"),
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = io.BytesIO(b"%PDF-1.4\n"), []
    out.seek(0, 2)
    for i, o in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode() + o + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    out.write(b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets))
    out.write(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def blank_pdf() -> bytes:
    from pypdf import PdfWriter

    w, b = PdfWriter(), io.BytesIO()
    w.add_blank_page(612, 792)  # what a scan looks like to a text extractor: pages, no text
    w.write(b)
    return b.getvalue()


def docx_file(paragraph: str) -> bytes:
    from docx import Document

    d, b = Document(), io.BytesIO()
    d.add_paragraph(paragraph)
    d.save(b)
    return b.getvalue()


@pytest.fixture
async def kb(env):
    """(client, headers, app, db) and a clean-up of every document the test made, leaving the index in step."""
    client, make_key, sm = env
    c, app = await client(max_upload_mb=1)
    h = {"X-API-Key": await make_key()}
    made: list[str] = []
    yield c, h, app, sm, made
    async with sm() as s:
        await s.execute(text("DELETE FROM documents WHERE id = ANY(CAST(:d AS uuid[]))"), {"d": made})
        await s.commit()
    await app.state.documents.reindex()


async def upload(c, h, name, data, made, **form):
    r = await c.post("/documents", headers=h, files={"file": (name, data)}, data=form)
    if r.status_code == 201:
        made.append(r.json()["document_id"])
    return r


async def counts(app, sm, doc_id):
    async with sm() as s:
        n = (await s.execute(text("SELECT count(*) FROM source_chunks WHERE document_id = :d AND run_id IS NULL "
                                  "AND faiss_id IS NOT NULL"), {"d": doc_id})).scalar_one()
    return n, app.state.documents.faiss.ntotal, await app.state.documents.db_vector_count()


async def test_upload_puts_chunks_in_the_db_and_faiss_and_a_duplicate_is_409(kb):
    c, h, app, sm, made = kb
    before = app.state.documents.faiss.ntotal
    r = await upload(c, h, "acme-memo.md", BODY.encode(), made, doc_type="competitor_brief",
                     metadata=json.dumps({"team": "pricing"}))
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["title"] == "acme-memo" and b["doc_type"] == "competitor_brief" and b["num_chunks"] >= 2 and b["ingested_at"]
    in_db, ntotal, db_total = await counts(app, sm, b["document_id"])
    assert in_db == b["num_chunks"] and ntotal == before + in_db and ntotal == db_total
    hit = app.state.documents.faiss.search("How much will the Acme Pro plan cost per seat?", k=3)
    assert hit and hit[0][1] > 0.5  # the real MiniLM embedder finds the memo

    is_envelope(await upload(c, h, "copy.txt", BODY.encode(), made), 409, "DUPLICATE_DOCUMENT")  # same text, new name
    got = (await c.get(f"/documents/{b['document_id']}", headers=h)).json()
    assert got["metadata"] == {"team": "pricing"} and len(got["first_chunks"]) == min(3, b["num_chunks"])
    listed = (await c.get("/documents", headers=h, params={"q": "acme-memo"})).json()
    assert [d["document_id"] for d in listed["items"]] == [b["document_id"]]


async def test_pdf_and_docx_are_read_and_bad_files_are_refused_clearly(kb):
    c, h, _, _, made = kb
    r = await upload(c, h, "q1.pdf", text_pdf("Coda raised the Pro plan to 12 dollars per Doc Maker in 2026."), made)
    assert r.status_code == 201, r.text
    r = await upload(c, h, "notes.docx", docx_file("Airtable Team plan costs 20 dollars per seat per month."), made)
    assert r.status_code == 201, r.text
    assert "OCR" in is_envelope(await upload(c, h, "scan.pdf", blank_pdf(), made), 415, "UNSUPPORTED_MEDIA_TYPE")["message"]
    is_envelope(await upload(c, h, "tool.exe", b"MZ\x90\x00", made), 415, "UNSUPPORTED_MEDIA_TYPE")
    is_envelope(await upload(c, h, "big.txt", b"a " * 600_000, made), 413, "PAYLOAD_TOO_LARGE")  # limit is 1 MB here
    is_envelope(await upload(c, h, "broken.pdf", b"%PDF-1.4 not really", made), 422, "VALIDATION_ERROR")
    is_envelope(await upload(c, h, "empty.txt", b"   \n", made), 422, "VALIDATION_ERROR")
    is_envelope(await upload(c, h, "m.txt", b"some text here", made, metadata="[1]"), 422, "VALIDATION_ERROR")
    is_envelope(await upload(c, h, "m.txt", b"some text here", made, doc_type="poem"), 422, "VALIDATION_ERROR")


async def test_delete_drops_the_vectors_and_keeps_faiss_and_db_in_step(kb):
    c, h, app, sm, made = kb
    a = (await upload(c, h, "a.md", BODY.encode(), made)).json()
    b = (await upload(c, h, "b.md", BODY.replace("Acme", "Brightlytics").encode(), made)).json()
    total = app.state.documents.faiss.ntotal
    r = await c.delete(f"/documents/{a['document_id']}", headers=h)
    assert r.status_code == 202 and r.json() == {"status": "reindexed"}
    _, ntotal, db_total = await counts(app, sm, b["document_id"])
    assert ntotal == total - a["num_chunks"] and ntotal == db_total
    assert (await c.get(f"/documents/{a['document_id']}", headers=h)).status_code == 404
    assert (await c.delete(f"/documents/{a['document_id']}", headers=h)).status_code == 404
    async with sm() as s:  # the survivor's renumbered ids still point at its own text
        rows = (await s.execute(text("SELECT faiss_id, text FROM source_chunks WHERE document_id = :d AND run_id IS NULL"),
                                {"d": b["document_id"]})).all()
    docs = app.state.documents
    for fid, chunk in rows:  # the vector stored at each renumbered id is the embedding of that row's own text
        assert np.allclose(docs.faiss.index.reconstruct(int(fid)), docs.faiss.embedder.embed([chunk])[0], atol=1e-5)
    health = (await c.get("/health")).json()["checks"]["faiss"]
    assert health["consistent_with_db"] is True and health["vectors"] == db_total and health["status"] == "ready"
    r = await c.post("/documents/reindex", headers=h)
    assert r.status_code == 202 and r.json()["vectors"] == db_total


async def test_a_new_server_rebuilds_an_index_that_does_not_match_the_db(kb, env):
    c, h, _, _, made = kb
    await upload(c, h, "a.md", BODY.encode(), made)
    client, _, _ = env
    _, app2 = await client(max_upload_mb=1)  # a fresh, empty index file: startup must rebuild it from the database
    assert app2.state.documents.faiss.ntotal == await app2.state.documents.db_vector_count() > 0


async def test_documents_need_a_key(kb):
    c, _, _, _, _ = kb
    is_envelope(await c.get("/documents"), 401, "UNAUTHORIZED")
    is_envelope(await c.post("/documents", files={"file": ("a.txt", b"x")}), 401, "UNAUTHORIZED")
    is_envelope(await c.get(f"/documents/{uuid.uuid4()}", headers={"X-API-Key": "nope"}), 401, "UNAUTHORIZED")
