"""Single source of configuration. Fails fast naming any missing required variable."""
from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    # LLM (provider-agnostic names; Gemini in this build, see DECISIONS D-015)
    llm_provider: str = "gemini"
    gemini_api_key: SecretStr = SecretStr("")  # needed only when llm_provider=gemini
    groq_api_key: SecretStr = SecretStr("")  # needed only when llm_provider=groq
    llm_model: str = "gemini-4-hydrogen"
    llm_model_fast: str = "gemini-3.5-flash-lite"
    llm_model_fallback: str = ""  # used when the main model stays overloaded (503/429); empty = no fallback
    llm_model_fast_fallback: str = ""
    llm_send_temperature: bool = True
    llm_tpm_limit: int = 0  # tokens per minute per model to stay under (0 = no client-side throttle); Groq free tier: 8000
    price_in_per_mtok: float = 0
    price_out_per_mtok: float = 0
    price_fast_in_per_mtok: float = 0
    price_fast_out_per_mtok: float = 0

    # Search
    tavily_api_key: SecretStr
    serpapi_api_key: SecretStr | None = None

    # Database
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "research"
    postgres_user: str = "research"
    postgres_password: SecretStr

    api_key: SecretStr

    # Embeddings / FAISS / chunking
    embedding_backend: str = "sentence_transformers"  # or "hash" (offline fake)
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    faiss_index_path: str = "./data/faiss/internal.index"
    chunk_size_tokens: int = 250
    chunk_overlap_tokens: int = 40

    # Pipeline limits
    top_k_per_subquery: int = 8
    max_subqueries: int = 5
    min_independent_sources: int = 2
    max_claims: int = 60
    extract_chunks_per_call: int = 10
    max_claim_clusters: int = 25
    judge_clusters_per_call: int = 5
    critique_pass_threshold: float = Field(0.80, ge=0, le=1)
    max_revisions: int = Field(3, ge=1, le=5)
    min_score_gain: float = 0.01
    run_timeout_seconds: int = 600
    run_max_cost_usd: float = 1.00

    # API
    rate_limit_per_minute: int = 10
    max_concurrent_runs: int = 2
    max_queued_runs: int = 5
    max_upload_mb: int = 10
    allow_query_api_key: bool = False
    trace_full_prompts: bool = False
    log_level: str = "INFO"

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password.get_secret_value()}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # required fields come from env
