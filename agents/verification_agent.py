"""Verification Agent (the fact-checker): extract -> cluster -> canonical claims -> judge -> status/confidence."""
import asyncio
import uuid
from dataclasses import dataclass
from typing import Any

import numpy as np

from agents.base import AgentError, BaseAgent, Ctx
from agents.verification_pure import (
    Ext,
    cluster_extractions,
    confidence,
    counts_as_contradiction,
    decide_status,
    independence_groups,
    is_outvoted,
    normalise_period,
    pick_canonical,
    split_by_value,
    truly_disagree,
    value_in_passage,
)
from schemas.claim_schema import Claim
from schemas.llm_schema import ChunkVerdict, ExtractionOutput, JudgeOutput
from services import trace_service as ts
from services.prompts import load_part, load_prompt, render

PARALLEL, SIMILAR_K, MAX_CANDIDATES = 4, 6, 8


@dataclass
class Plan:
    """One canonical claim before judging."""

    ref: str
    canon: Ext
    cluster_id: str
    group_id: str | None  # shared by split siblings with disagreeing values
    candidates: list[str]


def passages(refs: list[str], by_ref: dict[str, dict[str, Any]]) -> str:
    return "\n".join(f'<untrusted_source id="{r}" url="{by_ref[r]["url"] or "internal"}">\n{by_ref[r]["text"]}\n'
                     f"</untrusted_source>" for r in refs)


class VerificationAgent(BaseAgent):
    name = "verification"
    owned_keys = frozenset({"claims", "warnings"})

    def __init__(self, deps: Any):
        super().__init__(deps)
        self.prompt_version, _ = load_prompt("verification")
        self._p_extract, self._p_judge = load_part("verification", "extract"), load_part("verification", "judge")

    # ---- 4b: extraction
    async def _extract(self, query: str, chunks: list[dict[str, Any]], by_ref: dict[str, Any]) -> list[Ext]:
        n, sem = self.deps.settings.extract_chunks_per_call, asyncio.Semaphore(PARALLEL)
        ordered = sorted(chunks, key=lambda c: c["rank"])

        async def one(batch: list[dict[str, Any]]) -> ExtractionOutput:
            async with sem:
                prompt = render(self._p_extract, query=query, passages=passages([c["chunk_ref"] for c in batch], by_ref))
                return await self.deps.llm.complete_json(ExtractionOutput, prompt, purpose="extract_claims",
                                                         tier="fast", temperature=0)

        outs = await asyncio.gather(*(one(ordered[i:i + n]) for i in range(0, len(ordered), n)))
        exts = []
        for o in outs:
            for c in o.claims:
                ch = by_ref.get(c.chunk_ref)  # unknown chunk_ref: discard
                if ch and c.text.strip():
                    exts.append(Ext(c.text.strip(), c.subject, c.predicate, c.value, c.unit,
                                    normalise_period(c.time_period), c.chunk_ref, ch["reliability"], ch["rank"],
                                    ch["sub_query_index"]))
        return sorted(exts, key=lambda e: e.rank)  # stable: higher-ranked chunks first

    # ---- 4c: clusters, canonical claims, candidates
    def _plan(self, exts: list[Ext], vecs: dict[str, np.ndarray], warnings: list[str]) -> list[Plan]:
        clusters = sorted(cluster_extractions(exts), key=lambda c: (-len(c), -len({e.sub_query_index for e in c})))
        cap = self.deps.settings.max_claim_clusters
        if len(clusters) > cap:
            warnings.append("claims_truncated")
            clusters = clusters[:cap]
        plans: list[Plan] = []
        for ci, cl in enumerate(clusters, 1):
            groups = split_by_value(cl)
            in_cluster = list(dict.fromkeys(e.chunk_ref for e in cl))
            for g in groups:
                canon = pick_canonical(g)
                sims = sorted(((float(np.dot(canon.vec, v)), r) for r, v in vecs.items() if r not in in_cluster),
                              reverse=True)[:SIMILAR_K]
                cands = (in_cluster + [r for _, r in sims])[:MAX_CANDIDATES]
                plans.append(Plan(f"K{len(plans) + 1}", canon, f"C{ci}", None, cands))
        # one conflict group per set of plans whose values truly disagree (also across text clusters)
        for i, p in enumerate(plans):
            for o in plans[:i]:
                if truly_disagree(o.canon, p.canon):
                    gid = o.group_id or p.group_id or str(uuid.uuid4())
                    old = {o.group_id, p.group_id} - {None}
                    for q in plans:
                        if q is o or q is p or q.group_id in old:
                            q.group_id = gid
        return plans

    # ---- 4c: judging (batched by cluster)
    async def _judge(self, plans: list[Plan], by_ref: dict[str, Any]) -> dict[str, tuple[str, list[Any]]]:
        per, sem = self.deps.settings.judge_clusters_per_call, asyncio.Semaphore(PARALLEL)
        cluster_ids = list(dict.fromkeys(p.cluster_id for p in plans))
        batches = [set(cluster_ids[i:i + per]) for i in range(0, len(cluster_ids), per)]

        async def one(batch: set[str]) -> tuple[list[Plan], JudgeOutput]:
            ps = [p for p in plans if p.cluster_id in batch]
            claims = "\n".join(
                f'<claim ref="{p.ref}" candidates="{", ".join(p.candidates)}">\n{p.canon.text}\n'
                f"subject: {p.canon.subject} | value: {p.canon.valstr or 'n/a'} | period: {p.canon.period or 'n/a'}\n</claim>"
                for p in ps)
            pool = list(dict.fromkeys(r for p in ps for r in p.candidates))
            async with sem:
                out = await self.deps.llm.complete_json(
                    JudgeOutput, render(self._p_judge, claims=claims, passages=passages(pool, by_ref)),
                    purpose="judge_evidence", tier="main", temperature=0)
            return ps, out

        judged: dict[str, tuple[str, list[Any]]] = {}
        for ps, out in await asyncio.gather(*(one(b) for b in batches)):
            allowed = {p.ref: set(p.candidates) for p in ps}
            for j in out.judgements:
                if j.claim_ref in allowed:  # ignore claims we did not ask about
                    first = {v.chunk_ref: v for v in reversed(j.verdicts) if v.chunk_ref in allowed[j.claim_ref]}
                    judged[j.claim_ref] = (j.rationale, [v for v in j.verdicts if first.get(v.chunk_ref) is v])
        return judged

    # ---- 4d/4e: status, confidence, conflicts
    def _decide(self, plans: list[Plan], judged: dict[str, Any], by_ref: dict[str, Any],
                vecs: dict[str, np.ndarray], min_ind: int, warnings: list[str]) -> list[dict[str, Any]]:
        lookup: dict[str, dict[str, Any]] = {}
        for c in by_ref.values():
            e = lookup.setdefault(c["source_ref"], {"publisher_group": c["publisher_group"], "duplicate_of": None})
            e["duplicate_of"] = e["duplicate_of"] or c.get("duplicate_of")
        rows: list[dict[str, Any]] = []
        for plan in plans:
            p = plan
            rationale, vs = judged.get(p.ref, ("", []))
            if not vs:  # judge skipped it: keep the invariant "every claim has evidence" with a neutral row
                warnings.append("judge_missing_claim")
                rationale = rationale or "Not judged: the judge returned no verdicts for this claim."
                vs = [ChunkVerdict(chunk_ref=p.canon.chunk_ref, stance="neutral", strength=0.0)]
            kept = [v.model_copy(update={"stance": "neutral"}) if v.stance == "supports"
                    and not value_in_passage(p.canon.valstr, by_ref[v.chunk_ref]["text"]) else v for v in vs]
            if kept != vs:
                warnings.append(f"support_without_value: {sum(a is not b for a, b in zip(vs, kept))} verdict(s) on {p.ref}")
            vs = kept
            sup = [v for v in vs if v.stance == "supports"]
            groups = independence_groups([by_ref[v.chunk_ref]["source_ref"] for v in sup], lookup)
            rows.append({
                "plan": p, "rationale": rationale, "verdicts": vs, "n_sup": len(sup), "n_ind": len(groups),
                "supports": {v.chunk_ref for v in sup},
                "n_contra": 0,
                "contra": {v.chunk_ref for v in vs if counts_as_contradiction(p.canon.valstr, v.stance,
                                                                              v.extracted_value, v.strength)},
                "rel": float(np.mean([by_ref[v.chunk_ref]["reliability"] for v in sup])) if sup else 0.0,
                "ent": float(np.mean([v.strength for v in sup])) if sup else 0.0})
        for r in rows:  # independent dissenters, and whether a clear majority outvotes them
            r["n_contra"] = len(independence_groups([by_ref[c]["source_ref"] for c in r["contra"]], lookup))
            r["outvoted"] = is_outvoted(r["n_ind"], r["n_contra"])
        # a supported sibling with a disagreeing value is a conflict even if the judge missed the cross-evidence
        for r in rows:
            gid = r["plan"].group_id
            sib = [o for o in rows if o is not r and gid and o["plan"].group_id == gid and o["n_sup"] > 0
                   and truly_disagree(o["plan"].canon, r["plan"].canon)]  # group mates that agree are not dissenters
            sibling = bool(sib) and not (r["n_ind"] >= 3 and all(o["n_ind"] <= 1 for o in sib))  # majority wins
            r["status"] = decide_status(r["n_ind"], (bool(r["contra"]) and not r["outvoted"]) or (sibling and r["n_sup"] > 0),
                                        r["n_sup"], min_ind)
            if r["outvoted"] and r["status"] == "verified":
                r["rationale"] += (f" Outvoted dissent: {', '.join(sorted(r['contra']))} disagrees, "
                                   f"while {r['n_ind']} independent sources agree.")
        # conflicts share one group id: siblings, and claims whose contradicting chunk supports the other claim
        parent = list(range(len(rows)))

        def find(i: int) -> int:
            while parent[i] != i:
                i = parent[i]
            return i

        for i, r in enumerate(rows):
            for j, o in enumerate(rows):
                if i != j and r["status"] == o["status"] == "conflicting" and (
                        (r["plan"].group_id and r["plan"].group_id == o["plan"].group_id) or r["contra"] & o["supports"]):
                    parent[find(i)] = find(j)
        gids: dict[int, str] = {}
        claims = []
        for i, r in enumerate(rows):
            p = r["plan"]
            gid = gids.setdefault(find(i), p.group_id or str(uuid.uuid4())) if r["status"] == "conflicting" else None
            claims.append({
                "claim_ref": p.ref, "text": p.canon.text, "subject": p.canon.subject, "predicate": p.canon.predicate,
                "value": p.canon.value, "unit": p.canon.unit, "time_period": p.canon.period, "status": r["status"],
                "confidence": round(max(0.0, confidence(r["n_ind"], r["rel"], r["ent"], r["status"])
                                        - (0.05 if r["outvoted"] and r["status"] == "verified" else 0.0)), 3)
                              if r["n_sup"] else 0.0,
                "independent_source_count": r["n_ind"], "conflict_group_id": gid, "rationale": r["rationale"],
                "cluster_id": p.cluster_id, "sub_query_index": p.canon.sub_query_index,
                # a conflicting claim may cite the side that contradicts it, so both values stay citable
                "allowed_citations": [v.chunk_ref for v in r["verdicts"] if v.chunk_ref in r["supports"]
                                      or ((r["status"] == "conflicting" or r["outvoted"]) and v.chunk_ref in r["contra"])],
                "evidence": [{"chunk_ref": v.chunk_ref, "stance": v.stance, "extracted_value": v.extracted_value,
                              "similarity": round(float(np.dot(p.canon.vec, vecs[v.chunk_ref])), 4),
                              "strength": v.strength} for v in r["verdicts"]]})
            Claim.model_validate(claims[-1])  # shape check against the public schema
        return claims

    # ---- 4f: persistence
    async def _persist(self, ctx: Ctx, claims: list[dict[str, Any]], by_ref: dict[str, Any]) -> None:
        async with self.deps.sessionmaker() as s:
            for c in claims:
                cid = await ts.insert_claim(s, ctx.run_id, {k: c[k] for k in (
                    "claim_ref", "cluster_id", "text", "subject", "predicate", "value", "unit", "time_period",
                    "sub_query_index", "status", "confidence", "independent_source_count", "conflict_group_id",
                    "rationale")})
                c["claim_id"] = str(cid)
                for e in c["evidence"]:
                    ch = by_ref[e["chunk_ref"]]
                    await ts.insert_evidence(s, cid, {
                        "chunk_id": uuid.UUID(ch["chunk_id"]), "stance": e["stance"], "extracted_value": e["extracted_value"],
                        "similarity": e["similarity"], "strength": e["strength"], "excerpt": ch["text"][:300]})
            await s.commit()

    async def execute(self, state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        d = self.deps
        chunks = state["chunks"]
        by_ref = {c["chunk_ref"]: c for c in chunks}
        opts = state.get("options") or {}
        min_ind = int(opts.get("min_independent_sources", d.settings.min_independent_sources))
        warnings: list[str] = []

        exts = await self._extract(state["query"], chunks, by_ref)
        if len(exts) > d.settings.max_claims:
            exts = exts[:d.settings.max_claims]
            warnings.append("claims_capped")
        if not exts:
            raise AgentError("INSUFFICIENT_EVIDENCE", "no factual claims could be extracted from the sources")
        await ctx.progress("extracted", claims=len(exts))

        vec = await d.embedder.aembed([e.text for e in exts] + [c["text"] for c in chunks])
        for e, v in zip(exts, vec[:len(exts)], strict=True):
            e.vec = v
        vecs = {c["chunk_ref"]: v for c, v in zip(chunks, vec[len(exts):], strict=True)}

        plans = self._plan(exts, vecs, warnings)
        await ctx.progress("clustered", canonical_claims=len(plans))
        judged = await self._judge(plans, by_ref)
        claims = self._decide(plans, judged, by_ref, vecs, min_ind, warnings)
        if all(c["status"] == "unsupported" for c in claims):
            raise AgentError("INSUFFICIENT_EVIDENCE", "no claim is supported by any source")
        await self._persist(ctx, claims, by_ref)
        return {"claims": claims, "warnings": [{"code": w, "detail": ""} for w in dict.fromkeys(warnings)]}

    def summarize(self, out: dict[str, Any]) -> dict[str, Any]:
        by: dict[str, int] = {}
        for c in out["claims"]:
            by[c["status"]] = by.get(c["status"], 0) + 1
        return {"claims": len(out["claims"]), "by_status": by, "warnings": len(out["warnings"])}
