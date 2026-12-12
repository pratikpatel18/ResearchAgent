from config import Settings


def mk_settings(**kw):
    base = {"gemini_api_key": "x", "tavily_api_key": "x", "postgres_password": "x", "api_key": "x",
            "price_in_per_mtok": 1.0, "price_out_per_mtok": 2.0, "price_fast_in_per_mtok": 0.5,
            "price_fast_out_per_mtok": 1.0, "llm_model": "main-m", "llm_model_fast": "fast-m"}
    return Settings(_env_file=None, **{**base, **kw})
