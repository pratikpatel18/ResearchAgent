# Architecture diagrams

> Drawn from the code as of 2026-12-16 (`graph/workflow.py`, `graph/routing.py`, `services/`, `tools/`, `docker-compose.yml`). The text version with the reasoning behind each choice is [ARCHITECTURE.md](ARCHITECTURE.md). The diagrams below are Mermaid, which GitHub renders directly.

## 1. System overview

Everything except the LLM and the search API runs in Docker on your machine.

```mermaid
flowchart LR
    user["Analyst or integrator"]

    subgraph docker["Docker Compose stack: ports bound to this machine only"]
        direction LR
        dash["dashboard<br/>Streamlit :8501"]

        subgraph apic["api container: FastAPI :8000 (read-only filesystem)"]
            direction TB
            routers["Routers<br/>API-key auth, rate limit, validation"]
            svc["Services<br/>run, trace, events (SSE), export, llm_client"]
            lg["LangGraph workflow<br/>retrieval, verification, synthesis, critique, finalize"]
            tools["Tools<br/>web_search, faiss_retriever, citation_checker,<br/>chunker, url_safety"]
            routers --> svc --> lg --> tools
        end

        pg[("PostgreSQL 16<br/>runs, sources, claims, evidence,<br/>drafts, critiques, traces, LLM-call ledger")]
        faiss[("FAISS index<br/>your uploaded documents<br/>MiniLM embeddings, 384-d")]
    end

    llm["LLM provider<br/>Groq gpt-oss-120b (main), gpt-oss-20b (fast)<br/>or DeepSeek (OpenAI-compatible)"]
    search["Search API<br/>Tavily, SerpAPI fallback"]

    user --> dash
    user -. "REST" .-> routers
    dash -- "HTTP + SSE" --> routers
    svc --> pg
    tools --> faiss
    svc -- "prompts and passages" --> llm
    tools -- "sub-queries" --> search
```

## 2. One research run: the agent graph

Five nodes, one conditional edge. Critique decides whether to loop back to synthesis or finish.

```mermaid
flowchart TD
    start([question and report type]) --> retrieval

    retrieval["<b>Retrieval</b><br/>split the question into sub-queries (fast model)<br/>web search plus your documents (FAISS)<br/>chunk, dedupe, rank, persist S#-C# passages"]
    verification["<b>Verification</b><br/>extract atomic claims (fast model)<br/>normalise values, cluster, judge each claim<br/>against its passages (main model)<br/>status: verified, low_confidence, conflicting"]
    synthesis["<b>Synthesis</b> (main model)<br/>writes the report from the claim table only<br/>every statement carries claim and citation ids"]
    critique["<b>Critique</b> (main model plus plain code)<br/>hard gates HG1-HG7 by deterministic checks<br/>rubric score 0-1"]
    finalize["<b>Finalize</b><br/>pick the best draft, build Markdown<br/>outcome: passed, best_effort or failed"]

    retrieval --> verification --> synthesis --> critique
    critique -- "passed (score at or above 0.80, no gate failed)" --> finalize
    critique -- "revise: feedback list" --> synthesis
    critique -- "stop: 3 revisions used, score gain under 0.01,<br/>budget, cancel or error" --> finalize
    finalize --> done([report, claims, sources, trace])

    fail["INSUFFICIENT_EVIDENCE or NO_SOURCES_FOUND<br/>the run ends, no report is invented"]
    retrieval -. "no usable sources" .-> fail
    verification -. "no claim survives" .-> fail
    fail -.-> finalize
```

## 3. From a web page to a citation

Why a statement in the report can be traced back to its source.

```mermaid
flowchart LR
    page["Web page or<br/>uploaded document"] --> chunk["Passage S2-C3<br/>250 tokens, sentence-aware"]
    chunk --> claim["Atomic claim K7<br/>Plan costs $10 per user per month"]
    claim --> judge{"Judge: does the passage<br/>support or contradict it?"}
    judge --> status["Status from independent sources<br/>verified, low_confidence, conflicting"]
    status --> stmt["Report statement<br/>cites K7 and S2-C3"]
    stmt --> check{"Citation checker (plain code)<br/>id exists, passage was judged as support,<br/>numbers match, label matches status"}
    check -- "fails a gate" --> back["feedback to Synthesis"]
    check -- "passes" --> out["Report<br/>(popover shows the passage)"]
```

## 4. Stop rules, from `graph/routing.py`

| Condition | Result |
|---|---|
| Critique passed | finalize, outcome `passed` |
| A stop flag is set: cancel requested, budget exceeded, or an agent error | finalize |
| Revisions used reach `max_iterations` (3 by default) | finalize, `best_effort` |
| Score rose by less than 0.01 since the previous critique | finalize, `best_effort`: another revision is unlikely to help |
| Otherwise | back to synthesis with the critique's feedback |

## 5. What is deterministic and what is the model

| Step | Who decides |
|---|---|
| Splitting the question, extracting claims | LLM, fast model |
| Whether a passage supports or contradicts a claim | LLM, main model (the judge) |
| Normalising values, clustering, `verified` vs `conflicting`, confidence | plain code (`agents/verification_pure.py`) |
| Writing the report | LLM, main model; code checks every id and label afterwards |
| Hard gates HG1-HG7, URL safety, chunking, secret redaction | plain code |
