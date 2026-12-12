# EXTENSIONS.md: Optional add-ons (after v1.0)

> v1.1 · Core V1 is complete without any of these. Pick extensions for **portfolio value**. Each lists effort, acceptance criteria and what it changes.

## Decision summary

| ID | Extension | Effort | Value | Touches core? |
|---|---|---|---|---|
| X1 | n8n weekly-brief scheduler | 0.5–1 day | Automation / integration story | No (calls the public API) |
| X2 | Trained claim-verification model vs LLM judge | 4–6 days | ML depth, tackles the main limitation | Adds an optional verifier backend |
| X3 | Learned confidence calibrator | 1–2 days | Measured instead of hand-set confidence | Replaces one function |
| X4 | Source-reliability classifier | 2–3 days | Replaces heuristic prior | Replaces one function |
| X5 | pgvector vs FAISS comparison | 1–2 days | Production-migration evidence | Optional adapter |

**Recommended order:** X2 or X3 first (best ML signal), then X1 (cheap demo of automation).

## X1. n8n scheduler wrapper (agentic workflow around the API)

**What:** n8n is a low-code workflow tool, not a replacement for the LangGraph core. Use it as a thin automation layer.
**Workflow:** `Schedule Trigger (weekly)` → `HTTP Request POST /research` (header `X-API-Key`) → `Wait/Poll GET /research/{id}` until `completed` → `HTTP Request GET /report?format=md` → `Send Email / Slack` with the brief → on `best_effort` outcome, add a "needs human review" banner.
**Acceptance:** weekly brief arrives without manual action; failures notify; the API key lives in n8n credentials, not in the workflow JSON.
**Optional:** add a webhook completion callback (D12) to avoid polling.
**Why not build the whole system in n8n:** the critique loop with hard gates, deterministic citation checker, schema validation, unit tests and CI don't map to visual nodes.

## X2. Trained claim-verification model

**Problem:** the Verification Agent uses an LLM judge that can share the generator's blind spots (limitation #1).
**Approach:**
1. Build a labelled dataset: your `claim_labels` (~50, grow to 300+) plus public NLI data (e.g. MNLI/SNLI-style entailment pairs) for pretraining.
2. Fine-tune a small cross-encoder / NLI model (PyTorch + Hugging Face) to classify `(claim, chunk)` → `supports | contradicts | neutral`.
3. Add a `verifier_backend` setting (`llm` | `nli` | `ensemble`) behind the same interface as the judge.
4. Track experiments in **MLflow**; version the dataset with **DVC**; evaluate on a held-out set.
**Acceptance:** report accuracy/F1 of NLI vs LLM judge on the same held-out labelled claims; ensemble result; latency and cost comparison; reproducible with one command.
**Honest framing:** "evaluated whether a small fine-tuned verifier can replace or complement an LLM judge", whichever way the result goes.

## X3. Learned confidence calibrator

**Problem:** `confidence` is a hand-set formula.
**Approach:** features = independent source count, mean reliability, mean entailment, evidence stance mix, source recency; target = `claim_labels.grounded`; model = logistic regression or gradient boosting; calibrate with isotonic/Platt; evaluate with reliability curve and Brier score on a held-out split.
**Acceptance:** calibration plot in `EVALUATION.md`; `confidence()` swapped via a setting; fallback to the formula if no model file is present.

## X4. Source-reliability classifier

Replace the domain heuristic with a small classifier (domain type, TLD, HTTPS, presence of author/date, text features) trained on a hand-labelled list of ~200 domains. Acceptance: improved agreement with manual reliability labels versus the heuristic; stored model version in `config` snapshot.

## X5. pgvector comparison

Implement a `VectorStore` adapter for pgvector; benchmark latency/recall against FAISS on your corpus; document when each is appropriate (metadata filtering, transactional consistency vs raw speed).

## Data and schema changes needed

- X2/X3 reuse `claim_labels` (already in the schema); add `model_version` to `report`/`run.config` snapshot.
- X2 writes its entailment score into `claim_evidence.strength` (added in v1.1), so `confidence()` works unchanged with either backend.
- X4 needs a `domain_reliability` table (optional).
- No changes to the API surface except new optional settings.

## Guardrails

Extensions must keep CI green, stay behind settings (default = current behaviour), and add their own metrics to [EVALUATION.md](EVALUATION.md). Don't start any before the Definition of Done in [PROJECT_SPECS.md](PROJECT_SPECS.md) is met.
