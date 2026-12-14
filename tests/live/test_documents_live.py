"""Live (Groq + web search): a run cites an ingested internal document as origin=internal.

The document is made of claims a real run verified on the web (db/seed/demo_run.json), not invented facts (D-022).
"""
import asyncio
import json
import tempfile
import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text

from api.main import create_app
from config import get_settings
from scripts.seed_demo_data import SEED
from services.run_service import RunService

pytestmark = pytest.mark.live


def verified_notes() -> str:
    claims = json.loads(SEED.read_text(encoding="utf8"))["tables"]["claims"]
    lines = [c["text"] for c in claims if c["status"] == "verified"]
    return "Internal pricing notes (2026), checked against vendor pricing pages.\n\n" + "\n".join(f"- {t}" for t in lines)


def test_a_run_cites_an_ingested_document_as_internal():
    async def go():
        s = get_settings().model_copy(update={
            "faiss_index_path": str(Path(tempfile.gettempdir()) / f"ra-live-{uuid.uuid4().hex}.index")})
        svc = RunService.create(s)
        app = create_app(s, svc)
        async with app.router.lifespan_context(app):
            h = {"X-API-Key": s.api_key.get_secret_value()}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=60) as c:
                up = await c.post("/documents", headers=h, data={"doc_type": "competitor_brief"},
                                  files={"file": (f"notion-notes-{uuid.uuid4().hex[:6]}.md", verified_notes().encode())})
                assert up.status_code == 201, up.text
                doc_id = up.json()["document_id"]
                try:
                    r = await c.post("/research", headers=h, json={"query": "Compare 2026 pricing of Notion and Coda",
                                                                   "report_type": "competitor_brief"})
                    assert r.status_code == 202, r.text
                    rid = uuid.UUID(r.json()["run_id"])
                    await asyncio.wait_for(svc.wait(rid), timeout=s.run_timeout_seconds + 60)
                    run = (await c.get(f"/research/{rid}", headers=h)).json()
                    srcs = (await c.get(f"/research/{rid}/sources", headers=h)).json()["sources"]
                    return run, srcs
                finally:
                    async with svc.sm() as ses:
                        await ses.execute(text("DELETE FROM documents WHERE id = :d"), {"d": doc_id})
                        await ses.commit()

    run, srcs = asyncio.run(go())
    assert run["status"] == "completed", run
    internal = [x for x in srcs if x["origin"] == "internal"]
    assert internal, [(x["origin"], x["domain"]) for x in srcs]
    assert any(x["cited_in_final"] for x in internal), "the internal document was retrieved but not cited"
