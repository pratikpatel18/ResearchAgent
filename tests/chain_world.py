"""A small fixture world for running the four agents in sequence without the graph (Phase 7).

Search results come from the WALKTHROUGH sources; the LLM is scripted by responders that read the real prompts, so
chunk and claim ids are the ones Retrieval and Verification actually assign. Used by tests/integration and
scripts/chain_agents.py.
"""
import json
import re
from pathlib import Path
from typing import Any

from agents.base import Deps
from agents.critique_agent import CritiqueAgent
from agents.retrieval_agent import RetrievalAgent
from agents.synthesis_agent import SynthesisAgent
from agents.verification_agent import VerificationAgent
from services import trace_service as ts
from services.embed_service import Embedder
from tests.fakes import FakeLLM
from tests.unit.helpers import mk_settings
from tools.web_search import SearchOutcome, WebResult

G = Path(__file__).parent / "fixtures" / "golden"
load = lambda n: json.loads((G / n).read_text(encoding="utf8"))
APPEND = {"drafts", "critiques", "warnings"}  # the graph's append-reducer keys (Phase 8 replaces merge())
SUB_OF = {"S1": 0, "S2": 0, "S4": 0, "S3": 1, "S7": 1, "S8": 1, "S5": 2, "S6": 2}
DOMAINS = {"prwire.example": "prnewswire.com", "newsbeat.example": "businesswire.com",  # both map to publisher group "wire"
           "internal": "notes.acme-internal.example"}
NORM = lambda s: " ".join(s.split())


def merge(state: dict[str, Any], out: dict[str, Any]) -> dict[str, Any]:
    new = dict(state)
    for k, v in out.items():
        new[k] = new.get(k, []) + v if k in APPEND else v
    return new


class WorldSearcher:
    """Returns the golden sources that belong to each sub-query."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.subs = load("decompose_1.json")["sub_queries"]

    async def search(self, q: str, n: int = 8, include_domains: Any = None, exclude_domains: Any = None) -> SearchOutcome:
        self.calls.append(q)
        i = self.subs.index(q) if q in self.subs else 0
        out = []
        for c in load("chunks.json"):
            if SUB_OF[c["source_ref"]] == i:
                dom = DOMAINS.get(c["domain"], c["domain"])
                out.append(WebResult(f"Title {c['source_ref']}", f"https://{dom}/{c['source_ref'].lower()}", c["text"], dom, None))
        return SearchOutcome(out, "tavily")


class World:
    """Scripted LLM responders that translate the golden fixtures onto the ids the agents actually assigned."""

    def __init__(self) -> None:
        self.gold_text = {c["chunk_ref"]: NORM(c["text"]) for c in load("chunks.json")}
        self.gold_of: dict[str, str] = {}  # real chunk id -> golden chunk id, learned from the extraction prompt
        self.ext = load("extract_claims_1.json")["claims"]
        self.verdicts: dict[str, dict[str, dict[str, Any]]] = {}  # golden K -> golden chunk -> verdict
        for f in ("judge_evidence_1.json", "judge_evidence_2.json"):
            for j in load(f)["judgements"]:
                self.verdicts[j["claim_ref"]] = {v["chunk_ref"]: v for v in j["verdicts"]}
        self.rationale = {j["claim_ref"]: j["rationale"] for f in ("judge_evidence_1.json", "judge_evidence_2.json")
                          for j in load(f)["judgements"]}

    @staticmethod
    def passages(prompt: str) -> dict[str, str]:
        return {m[0]: NORM(m[1]) for m in re.findall(r'<untrusted_source id="(S\d+-C\d+)"[^>]*>\n(.*?)\n</untrusted_source>', prompt, re.DOTALL)}

    def extract(self, prompt: str) -> dict[str, Any]:
        for real, txt in self.passages(prompt).items():
            self.gold_of[real] = next((g for g, t in self.gold_text.items() if t == txt), "")
        real_of = {g: r for r, g in self.gold_of.items() if g}
        return {"claims": [{**c, "chunk_ref": real_of[c["chunk_ref"]]} for c in self.ext if c["chunk_ref"] in real_of]}

    def judge(self, prompt: str) -> dict[str, Any]:
        ext_chunk = {NORM(c["text"]): c["chunk_ref"] for c in self.ext}
        out = []
        for ref, cands, text in re.findall(r'<claim ref="(K\d+)" candidates="([^"]*)">\n(.*?)\n', prompt):
            g = ext_chunk.get(NORM(text))
            gk = next((k for k, v in self.verdicts.items() if g in v and v[g]["stance"] == "supports"), None)
            verdicts = []
            for real in (c.strip() for c in cands.split(",")):
                v = self.verdicts.get(gk or "", {}).get(self.gold_of.get(real, ""))
                verdicts.append({"chunk_ref": real, "stance": v["stance"] if v else "neutral",
                                 "extracted_value": v.get("extracted_value") if v else None,
                                 "strength": v["strength"] if v else 0.1})
            out.append({"claim_ref": ref, "rationale": self.rationale.get(gk or "", "No golden judgement; neutral."),
                        "verdicts": verdicts})
        return {"judgements": out}

    def synthesize(self, prompt: str) -> dict[str, Any]:
        """A small rule-based writer: one hedged or plain statement per claim, conflicts shown, nothing invented."""
        rows = []
        for ln in re.findall(r"^(K\d+) \| (\w+) \| ([\d.]+) \| ([^|]*)\| (.*?) \| [^|]*\| [^|]*\| ([^|\n]*)", prompt, re.MULTILINE):
            ref, status, _, grp, txt, cites = ln
            rows.append({"ref": ref, "status": status, "grp": grp.strip(), "text": txt.strip(),
                         "cites": [c.strip() for c in cites.split(",") if c.strip()]})
        keys = re.findall(r"^- ([\w:' ]+?): ([^(]+?) \(required|^- ([\w:' ]+?): ([^(]+?) \(optional", prompt, re.MULTILINE)
        sections_wanted = [(a or c, b or d) for a, b, c, d in keys]

        def st(r: dict[str, Any]) -> dict[str, Any]:
            hedge = {"verified": "", "low_confidence": "One source reports that ", "conflicting": "Sources report that "}[r["status"]]
            t = hedge + r["text"]
            return {"text": t, "citations": r["cites"], "claim_refs": [r["ref"]], "confidence_label": r["status"]}

        sections, used = [], set()
        for key, title in sections_wanted:
            if not key.startswith("findings:"):
                continue
            ent = key.split(":", 1)[1].lower()
            mine = [r for r in rows if r["text"].lower().startswith(ent)]
            if mine:
                used |= {r["ref"] for r in mine}
                sections.append({"key": key, "title": title.strip(), "statements": [st(r) for r in mine], "table": None})
        conflicts, groups = [], {}
        for r in rows:
            if r["status"] == "conflicting":
                groups.setdefault(r["grp"] or r["ref"], []).append(r)
        for members in groups.values():
            if len(members) >= 2:
                conflicts.append({"topic": "Sources disagree on a reported figure", "positions": [st(r) for r in members],
                                  "note": "The sources report different values; none is preferred."})
        head = [s["statements"][0] for s in sections[:4]]
        low = [st(r) for r in rows if r["status"] == "low_confidence" and r["ref"] in used]
        return {"title": "Competitor pricing brief", "executive_summary": {"key": "executive_summary", "title": "Executive summary",
                "statements": head}, "sections": sections, "changes_made": [],
                "confidence_notes": {"conflicts": conflicts, "low_confidence": low, "limitations": []}}


def make_llm(world: World | None = None) -> FakeLLM:
    w = world or World()
    return FakeLLM({"decompose": [load("decompose_1.json")], "extract_claims": [w.extract], "judge_evidence": [w.judge],
                    "synthesize": [w.synthesize], "critique": [load("critique_rubric_2.json")]})


async def run_chain(sm: Any, llm: Any = None, searcher: Any = None, embedder: Any = None, settings: Any = None,
                    query: str = "Compare 2026 pricing changes of Acme, Brightlytics and Chartwell",
                    report_type: str = "competitor_brief") -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Retrieval -> Verification -> Synthesis -> Critique, merged by hand. Returns (final state, raw outputs)."""
    st = settings or mk_settings(embedding_backend="hash")
    deps = Deps(sm, llm or make_llm(), embedder or Embedder(st), st, searcher or WorldSearcher())
    async with sm() as s:
        rid = await ts.create_run(s, query, report_type)
    state: dict[str, Any] = {"run_id": str(rid), "query": query, "report_type": report_type}
    outs: dict[str, dict[str, Any]] = {}
    for agent in (RetrievalAgent(deps), VerificationAgent(deps), SynthesisAgent(deps), CritiqueAgent(deps)):
        outs[agent.name] = out = await agent.run(state)
        state = merge(state, out)
    return state, outs
