# EVALUATION.md: Benchmark and measurement protocol

> v1.1 · How to produce **honest** numbers. Rule: a number may appear on a resume or in the README only if this protocol produced it.

## 1. What we measure

| Metric | Definition | Source |
|---|---|---|
| Time per report | `duration_ms` per run; compare with a hand-timed manual baseline on ≥ 3 queries | `benchmark_items`, `v_benchmark_summary` |
| Independent sources cited | Distinct domains among chunks cited in the final report | `v_run_metrics` |
| First-pass critique rate | % of runs whose iteration-1 critique passed | `critiques` |
| Spot-checked grounding | % of sampled claims where the cited chunk really supports the claim | `claim_labels`, `v_benchmark_accuracy` |
| Score lift | Mean (final score − first score) | `v_summary_metrics` |
| Cost per report | Sum of `llm_calls.cost_usd` | `research_runs.total_cost_usd` |
| Iterations used | Mean revisions per run | `research_runs.iterations_used` |

Report **both** first-pass rate and final pass rate; hiding the first one would be misleading.

## 2. Benchmark set

9 queries in `benchmarks/queries.yaml` (3 per report type), written **before** running and not tuned afterwards. The plan was 15–20; it was cut to 9 before any result was used, because Groq's free tier fits about 3 runs a day. The claim spot-check and the speed-up need no more runs; only the pass-rate interval gets wider.

| Type | Count | Example |
|---|---|---|
| `competitor_brief` | 3 | "Compare pricing changes of Mixpanel, Amplitude and Heap in 2026" |
| `sales_call_prep` | 3 | "Research Freshworks: funding, recent news, likely pain points" |
| `regulatory_summary` | 3 | "Summarise key obligations of India's DPDP Act for SaaS vendors" |

Mix easy (well-covered) and hard (sparse/conflicting) topics. Record the date of the run: web content changes.

## 3. Procedure

1. Freeze the code version and prompt versions; tag the commit.
2. Run `python -m benchmarks.run_benchmark` (sequential, one config). Save `benchmarks/results.md` and the DB dump.
3. **Manual baseline (≥ 3 queries):** with a stopwatch, do the same task by hand, covering search, reading ≥ 3 sources, note-taking and writing a similar brief. Record minutes via `PATCH /benchmarks/{id}/items/{item_id}`. Do these before looking at the pipeline output to avoid bias.
4. **Spot-check (~50 claims):** sample uniformly at random across runs (fixed seed), stratified so each status (`verified`, `low_confidence`, `conflicting`) is represented. For each claim open its cited chunk, decide **grounded / not grounded**, and label error type: `false_verified` · `false_conflict` · `wrong_chunk` · `other` (dashboard E10 or `POST /research/{id}/claims/{ref}/label`). Because the sample is stratified, report grounding **per status**, and compute the headline figure by weighting each status by its share of all included claims.
5. Compute the summaries (`v_benchmark_summary`, `v_benchmark_accuracy`); generate `results.md`.
6. Copy **only** these numbers into the README; include n (queries and claims), date, models, and caveats.

## 4. Labelling guide

| Judgement | Rule |
|---|---|
| Grounded | The chunk states or clearly implies the claim, including the number/date |
| Not grounded | Chunk is on-topic but doesn't contain the claim, or the numbers differ |
| Ambiguous | Mark not grounded and add a note; don't be generous |

If possible, have a second person label 20 claims to estimate inter-annotator agreement; report it.

### Uncertainty

With n ≈ 50 the uncertainty is large, so always report a 95 % **Wilson interval** next to a percentage. Example: 45/50 grounded = 90 %, interval ≈ 79–96 %. A reader (or interviewer) who sees the interval trusts the number more, not less.

## 5. Interpreting results

- Accuracy < 85 % → tighten verification prompts, raise `min_independent_sources`, review `false_verified` cases (see optional X2).
- First-pass rate very low → loosen nothing; inspect common critique feedback and fix retrieval/synthesis prompts.
- Large speed-up but low grounding → speed claim is worthless; say so.
- Cost over budget → use the fast model for extraction, reduce `top_k`/`max_subqueries`.

## 6. Reporting template (`benchmarks/results.md`)

```markdown
# Benchmark results: <date>
Config: models, prompt versions, thresholds, commit SHA. n = <queries> queries, <claims> spot-checked claims.

| Metric | Value | Notes |
|---|---|---|
| Avg pipeline time | x.x min | p50 / p95 |
| Manual baseline | xxx min (n=3) | hand-timed by <name> |
| Speed-up | x× | only on the 3 baseline queries |
| First-pass pass rate | xx % | final pass rate xx % |
| Independent sources / report | x.x | |
| Grounded claims | xx % (95 % CI aa–bb %, n=50) | per status: verified x %, low_conf y %, conflicting z %; errors: false_verified x, wrong_chunk y |
| Score lift (draft 1 → final) | +0.xx | |
| Cost / report | $0.xx | |

Limitations: LLM judge, sample sizes, single run date, search drift.
```

## 7. Threats to validity (write these down)

Small n · queries chosen by the author · manual baseline by one person · web content drifts between runs · the labeller knows the pipeline's output · same model family generates and judges.

## 8. Resume-safe phrasing

Good: "Reduced research-report turnaround from ~2 h (hand-timed, n=3) to ~4 min on a 15-query benchmark; 9X % of 50 spot-checked claims were grounded." Bad: any number not in `results.md`, or "100 % accurate".
