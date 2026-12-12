-- Generated from docs/DATABASE.md §4-5
CREATE EXTENSION IF NOT EXISTS pgcrypto;   -- gen_random_uuid()
CREATE EXTENSION IF NOT EXISTS pg_trgm;    -- fuzzy claim search (optional)

CREATE TYPE run_status      AS ENUM ('queued','running','completed','failed','cancelled');
CREATE TYPE run_outcome     AS ENUM ('passed','best_effort','cancelled','failed');
CREATE TYPE agent_name      AS ENUM ('retrieval','verification','synthesis','critique','finalize','system');
CREATE TYPE step_status     AS ENUM ('running','succeeded','failed','skipped');
CREATE TYPE source_origin   AS ENUM ('web','internal');
CREATE TYPE claim_status    AS ENUM ('verified','low_confidence','conflicting','unsupported');
CREATE TYPE evidence_stance AS ENUM ('supports','contradicts','neutral');
CREATE TYPE report_type     AS ENUM ('competitor_brief','sales_call_prep','regulatory_summary');

CREATE OR REPLACE FUNCTION set_updated_at() RETURNS trigger AS $$
BEGIN NEW.updated_at = now(); RETURN NEW; END; $$ LANGUAGE plpgsql;

-- ACCESS
CREATE TABLE api_keys (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  name TEXT NOT NULL,
  key_hash TEXT NOT NULL UNIQUE,                       -- SHA-256 hex
  rate_limit_per_min INTEGER NOT NULL DEFAULT 10 CHECK (rate_limit_per_min > 0),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_used_at TIMESTAMPTZ,
  revoked_at TIMESTAMPTZ
);

-- RUNS
CREATE TABLE research_runs (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  api_key_id UUID REFERENCES api_keys(id) ON DELETE SET NULL,
  idempotency_key TEXT,
  request_hash TEXT,                                   -- SHA-256 of the request body (idempotency conflict check)
  query TEXT NOT NULL CHECK (char_length(query) BETWEEN 5 AND 2000),
  report_type report_type NOT NULL DEFAULT 'competitor_brief',
  status run_status NOT NULL DEFAULT 'queued',
  outcome run_outcome,
  config JSONB NOT NULL DEFAULT '{}'::jsonb,           -- effective settings snapshot
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,         -- client tags
  sub_queries JSONB NOT NULL DEFAULT '[]'::jsonb,
  iterations_used INTEGER NOT NULL DEFAULT 0 CHECK (iterations_used >= 0),
  max_iterations INTEGER NOT NULL DEFAULT 3 CHECK (max_iterations BETWEEN 1 AND 5),
  final_score NUMERIC(4,3) CHECK (final_score BETWEEN 0 AND 1),
  passed_critique BOOLEAN,
  error_code TEXT, error_message TEXT,
  warnings JSONB NOT NULL DEFAULT '[]'::jsonb,
  total_input_tokens INTEGER NOT NULL DEFAULT 0,
  total_output_tokens INTEGER NOT NULL DEFAULT 0,
  total_cost_usd NUMERIC(10,4) NOT NULL DEFAULT 0,
  search_calls INTEGER NOT NULL DEFAULT 0,
  cancel_requested BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  started_at TIMESTAMPTZ, completed_at TIMESTAMPTZ, duration_ms INTEGER,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT chk_finished_has_outcome
    CHECK (status NOT IN ('completed','failed','cancelled') OR outcome IS NOT NULL)
);
CREATE TRIGGER trg_runs_updated BEFORE UPDATE ON research_runs
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE UNIQUE INDEX uq_idempotency ON research_runs (api_key_id, idempotency_key)
  WHERE idempotency_key IS NOT NULL;

-- OBSERVABILITY
CREATE TABLE agent_traces (
  id BIGSERIAL PRIMARY KEY,
  run_id UUID NOT NULL REFERENCES research_runs(id) ON DELETE CASCADE,
  step_index INTEGER NOT NULL,                          -- global order within the run
  agent agent_name NOT NULL,
  iteration INTEGER NOT NULL DEFAULT 0,
  status step_status NOT NULL DEFAULT 'running',
  prompt_version TEXT,
  input_summary JSONB NOT NULL DEFAULT '{}'::jsonb,
  output_summary JSONB NOT NULL DEFAULT '{}'::jsonb,
  tool_calls JSONB NOT NULL DEFAULT '[]'::jsonb,
  tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0,
  cost_usd NUMERIC(10,4) NOT NULL DEFAULT 0,
  error TEXT,
  started_at TIMESTAMPTZ NOT NULL DEFAULT now(), ended_at TIMESTAMPTZ, duration_ms INTEGER,
  UNIQUE (run_id, step_index)
);

CREATE TABLE llm_calls (
  id BIGSERIAL PRIMARY KEY,
  run_id UUID NOT NULL REFERENCES research_runs(id) ON DELETE CASCADE,
  trace_id BIGINT REFERENCES agent_traces(id) ON DELETE SET NULL,
  purpose TEXT NOT NULL,   -- decompose|extract_claims|judge_evidence|synthesize|critique|repair
  model TEXT NOT NULL, temperature NUMERIC(3,2),
  prompt_tokens INTEGER NOT NULL DEFAULT 0, completion_tokens INTEGER NOT NULL DEFAULT 0,
  latency_ms INTEGER, cost_usd NUMERIC(10,5) NOT NULL DEFAULT 0,
  success BOOLEAN NOT NULL DEFAULT TRUE, error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE run_events (                              -- SSE history; seq is the SSE event id
  id BIGSERIAL PRIMARY KEY,
  run_id UUID NOT NULL REFERENCES research_runs(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL,
  event TEXT NOT NULL,                                  -- run_started | agent_started | … | run_finished
  data JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (run_id, seq)
);

-- KNOWLEDGE / EVIDENCE
CREATE TABLE documents (                                -- internal KB (persistent)
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  title TEXT NOT NULL, filename TEXT,
  doc_type TEXT NOT NULL DEFAULT 'other',               -- competitor_brief|policy|report|other
  source_uri TEXT,
  content_hash TEXT NOT NULL,                           -- dedupe re-uploads (partial unique index below)
  num_chunks INTEGER NOT NULL DEFAULT 0,
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  is_active BOOLEAN NOT NULL DEFAULT TRUE,
  ingested_at TIMESTAMPTZ NOT NULL DEFAULT now(), deleted_at TIMESTAMPTZ
);

CREATE TABLE sources (                                  -- per-run distinct source
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  run_id UUID NOT NULL REFERENCES research_runs(id) ON DELETE CASCADE,
  source_ref TEXT NOT NULL,                             -- 'S3'
  origin source_origin NOT NULL,
  document_id UUID REFERENCES documents(id) ON DELETE SET NULL,
  url TEXT, title TEXT NOT NULL,
  domain TEXT NOT NULL,                                 -- registrable domain
  publisher_group TEXT,
  published_at TIMESTAMPTZ,
  retrieved_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  content_hash TEXT NOT NULL,
  duplicate_of UUID REFERENCES sources(id) ON DELETE SET NULL,
  reliability_score NUMERIC(3,2) NOT NULL DEFAULT 0.40 CHECK (reliability_score BETWEEN 0 AND 1),
  sub_query_index INTEGER,
  UNIQUE (run_id, source_ref),
  CONSTRAINT chk_web_has_url CHECK (origin <> 'web' OR url IS NOT NULL)
);

CREATE TABLE source_chunks (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  run_id UUID REFERENCES research_runs(id) ON DELETE CASCADE,   -- NULL = persistent internal chunk
  source_id UUID REFERENCES sources(id) ON DELETE CASCADE,
  document_id UUID REFERENCES documents(id) ON DELETE CASCADE,
  chunk_ref TEXT,                                               -- 'S3-C2' (per-run)
  origin_chunk_id UUID REFERENCES source_chunks(id) ON DELETE SET NULL,  -- run copy of a persistent internal chunk
  chunk_index INTEGER NOT NULL,
  text TEXT NOT NULL, token_count INTEGER NOT NULL,
  char_start INTEGER, char_end INTEGER,
  faiss_id BIGINT,                                              -- internal chunks only
  embedding_model TEXT, retrieval_score REAL, sub_query_index INTEGER,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT chk_chunk_owner CHECK (source_id IS NOT NULL OR document_id IS NOT NULL),
  CONSTRAINT chk_chunkref_per_run CHECK (run_id IS NULL OR chunk_ref IS NOT NULL)
);
CREATE UNIQUE INDEX uq_chunk_ref_per_run ON source_chunks (run_id, chunk_ref) WHERE run_id IS NOT NULL;
CREATE UNIQUE INDEX uq_faiss_id ON source_chunks (faiss_id) WHERE faiss_id IS NOT NULL;

-- VERIFICATION
CREATE TABLE claims (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  run_id UUID NOT NULL REFERENCES research_runs(id) ON DELETE CASCADE,
  claim_ref TEXT NOT NULL,                              -- 'K7' (K prefix: never confused with chunk refs)
  cluster_id TEXT,                                      -- verification cluster this canonical claim came from
  text TEXT NOT NULL, subject TEXT NOT NULL,
  predicate TEXT, value TEXT, unit TEXT, time_period TEXT, sub_query_index INTEGER,
  status claim_status NOT NULL,
  confidence NUMERIC(4,3) NOT NULL CHECK (confidence BETWEEN 0 AND 1),
  independent_source_count INTEGER NOT NULL DEFAULT 0 CHECK (independent_source_count >= 0),
  conflict_group_id UUID,                               -- same id = conflicting positions
  rationale TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (run_id, claim_ref),
  CONSTRAINT chk_conflict_has_group CHECK (status <> 'conflicting' OR conflict_group_id IS NOT NULL)
);

CREATE TABLE claim_evidence (
  id BIGSERIAL PRIMARY KEY,
  claim_id UUID NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
  chunk_id UUID NOT NULL REFERENCES source_chunks(id) ON DELETE CASCADE,
  stance evidence_stance NOT NULL,
  extracted_value TEXT, similarity REAL,
  strength REAL CHECK (strength BETWEEN 0 AND 1),      -- judge's entailment strength
  excerpt TEXT,                                         -- ≤ 300 chars for the UI
  UNIQUE (claim_id, chunk_id)
);

CREATE TABLE claim_labels (                             -- manual spot-check (accuracy metric, training data)
  id BIGSERIAL PRIMARY KEY,
  claim_id UUID NOT NULL UNIQUE REFERENCES claims(id) ON DELETE CASCADE,
  grounded BOOLEAN NOT NULL,                            -- is the claim supported by its cited chunk?
  error_type TEXT,                                      -- false_verified|false_conflict|wrong_chunk|other
  notes TEXT,
  labeled_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- DRAFTING & REVIEW
CREATE TABLE report_revisions (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  run_id UUID NOT NULL REFERENCES research_runs(id) ON DELETE CASCADE,
  revision INTEGER NOT NULL CHECK (revision >= 1),
  content JSONB NOT NULL,                               -- validated Report model
  markdown TEXT NOT NULL,
  changes_made JSONB NOT NULL DEFAULT '[]'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (run_id, revision)
);

CREATE TABLE report_citations (                         -- the citation map
  id BIGSERIAL PRIMARY KEY,
  revision_id UUID NOT NULL REFERENCES report_revisions(id) ON DELETE CASCADE,
  section_key TEXT NOT NULL, statement_idx INTEGER NOT NULL,
  claim_id UUID REFERENCES claims(id) ON DELETE SET NULL,
  chunk_id UUID NOT NULL REFERENCES source_chunks(id) ON DELETE CASCADE,
  UNIQUE (revision_id, section_key, statement_idx, chunk_id)
);

CREATE TABLE critiques (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  run_id UUID NOT NULL REFERENCES research_runs(id) ON DELETE CASCADE,
  revision_id UUID NOT NULL UNIQUE REFERENCES report_revisions(id) ON DELETE CASCADE,
  iteration INTEGER NOT NULL,
  score_factual_grounding NUMERIC(4,3) NOT NULL CHECK (score_factual_grounding BETWEEN 0 AND 1),
  score_completeness NUMERIC(4,3) NOT NULL CHECK (score_completeness BETWEEN 0 AND 1),
  score_source_coverage NUMERIC(4,3) NOT NULL CHECK (score_source_coverage BETWEEN 0 AND 1),
  score_confidence_calibration NUMERIC(4,3) NOT NULL CHECK (score_confidence_calibration BETWEEN 0 AND 1),
  score_clarity NUMERIC(4,3) NOT NULL CHECK (score_clarity BETWEEN 0 AND 1),
  overall_score NUMERIC(4,3) NOT NULL CHECK (overall_score BETWEEN 0 AND 1),
  pass_threshold NUMERIC(4,3) NOT NULL,
  hard_gate_failures JSONB NOT NULL DEFAULT '[]'::jsonb,   -- ["HG1","HG3"]
  passed BOOLEAN NOT NULL,
  feedback JSONB NOT NULL DEFAULT '[]'::jsonb,
  citation_check JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE reports (                                  -- final selected report
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  run_id UUID NOT NULL UNIQUE REFERENCES research_runs(id) ON DELETE CASCADE,
  revision_id UUID NOT NULL REFERENCES report_revisions(id),
  title TEXT NOT NULL, content JSONB NOT NULL, markdown TEXT NOT NULL,
  overall_score NUMERIC(4,3) NOT NULL, outcome run_outcome NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- EVALUATION
CREATE TABLE benchmark_runs (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  name TEXT NOT NULL, description TEXT,
  config JSONB NOT NULL DEFAULT '{}'::jsonb,
  status run_status NOT NULL DEFAULT 'queued',
  summary JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(), completed_at TIMESTAMPTZ
);
CREATE TABLE benchmark_items (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  benchmark_id UUID NOT NULL REFERENCES benchmark_runs(id) ON DELETE CASCADE,
  query TEXT NOT NULL,
  research_run_id UUID REFERENCES research_runs(id) ON DELETE SET NULL,
  manual_baseline_minutes NUMERIC(6,1),                 -- for the ~3 hand-timed queries
  pipeline_seconds NUMERIC(8,1),
  sources_cited INTEGER, first_pass_passed BOOLEAN, iterations_used INTEGER,
  evaluator_notes TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- INDEXES
CREATE INDEX idx_runs_status_created ON research_runs (status, created_at DESC);
CREATE INDEX idx_runs_api_key        ON research_runs (api_key_id);
CREATE INDEX idx_traces_run          ON agent_traces (run_id, step_index);
CREATE INDEX idx_llm_calls_run       ON llm_calls (run_id);
CREATE INDEX idx_sources_run         ON sources (run_id);
CREATE INDEX idx_sources_domain      ON sources (run_id, domain);
CREATE INDEX idx_chunks_run          ON source_chunks (run_id);
CREATE INDEX idx_chunks_source       ON source_chunks (source_id);
CREATE INDEX idx_chunks_document     ON source_chunks (document_id);
CREATE INDEX idx_claims_run_status   ON claims (run_id, status);
CREATE INDEX idx_claims_conflict     ON claims (conflict_group_id) WHERE conflict_group_id IS NOT NULL;
CREATE INDEX idx_claims_text_trgm    ON claims USING gin (text gin_trgm_ops);
CREATE INDEX idx_evidence_claim      ON claim_evidence (claim_id);
CREATE INDEX idx_evidence_chunk      ON claim_evidence (chunk_id);
CREATE INDEX idx_revisions_run       ON report_revisions (run_id, revision);
CREATE INDEX idx_citations_revision  ON report_citations (revision_id);
CREATE INDEX idx_critiques_run       ON critiques (run_id, iteration);
CREATE INDEX idx_documents_active    ON documents (is_active) WHERE is_active;
CREATE UNIQUE INDEX uq_documents_hash_active ON documents (content_hash) WHERE deleted_at IS NULL;
CREATE INDEX idx_run_events_run      ON run_events (run_id, seq);
CREATE INDEX idx_chunks_origin       ON source_chunks (origin_chunk_id) WHERE origin_chunk_id IS NOT NULL;
CREATE INDEX idx_bench_items_bench   ON benchmark_items (benchmark_id);

CREATE VIEW v_run_metrics AS
SELECT r.id AS run_id, r.query, r.status, r.outcome, r.duration_ms, r.iterations_used,
       r.passed_critique, r.final_score, r.total_cost_usd,
       (SELECT count(DISTINCT s.domain) FROM reports rp
          JOIN report_citations rc ON rc.revision_id = rp.revision_id
          JOIN source_chunks sc ON sc.id = rc.chunk_id
          JOIN sources s ON s.id = sc.source_id WHERE rp.run_id = r.id) AS independent_sources_cited,
       (SELECT passed FROM critiques c WHERE c.run_id = r.id AND c.iteration = 1)        AS first_pass_passed,
       (SELECT overall_score FROM critiques c WHERE c.run_id = r.id AND c.iteration = 1) AS first_score
FROM research_runs r WHERE r.status = 'completed';

CREATE VIEW v_summary_metrics AS
SELECT count(*) AS runs,
  round(avg(duration_ms)/1000.0, 1) AS avg_seconds_per_report,
  round((percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_ms) / 1000.0)::numeric, 1) AS p50_seconds,
  round(avg(independent_sources_cited), 2) AS avg_sources_per_report,
  round(100.0 * avg(first_pass_passed::int), 1) AS first_pass_rate_pct,
  round(avg(iterations_used), 2) AS avg_iterations,
  round(avg(total_cost_usd), 3) AS avg_cost_usd,
  round(avg(final_score - first_score), 3) AS avg_score_lift
FROM v_run_metrics;

CREATE VIEW v_benchmark_summary AS
SELECT benchmark_id, count(*) AS items,
  round(avg(pipeline_seconds)/60.0, 2) AS avg_pipeline_minutes,
  round(avg(manual_baseline_minutes), 1) AS avg_manual_minutes,
  round(avg(manual_baseline_minutes) /
        NULLIF(avg(pipeline_seconds) FILTER (WHERE manual_baseline_minutes IS NOT NULL)/60.0, 0), 1) AS speedup_x,
  round(100.0 * avg(first_pass_passed::int), 1) AS first_pass_rate_pct,
  round(avg(sources_cited), 2) AS avg_sources_cited
FROM benchmark_items GROUP BY benchmark_id;

CREATE VIEW v_benchmark_accuracy AS
SELECT bi.benchmark_id, count(*) AS claims_sampled,
  round(100.0 * avg(cl.grounded::int), 1) AS grounded_claims_pct
FROM benchmark_items bi
JOIN claims c        ON c.run_id = bi.research_run_id
JOIN claim_labels cl ON cl.claim_id = c.id
GROUP BY bi.benchmark_id;
