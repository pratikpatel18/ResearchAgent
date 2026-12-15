"""Provider abstraction for LLM calls (Gemini or Groq backend, chosen by LLM_PROVIDER). Only this module talks to a provider.

complete()/complete_json() add: transient-only retries, one schema-repair call, cost accounting,
a per-run budget checked BEFORE every call, and an injected ledger recorder.
"""
import contextlib
import json
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, ClassVar, Literal, Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError
from sqlalchemy import text
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential_jitter

from config import Settings
from services.logging_setup import redact

T = TypeVar("T", bound=BaseModel)
Tier = Literal["main", "fast"]
Recorder = Callable[[dict[str, Any]], Awaitable[None]]


class LLMError(Exception):
    pass


class TransientLLMError(LLMError):
    """429 / 5xx / 529 / timeout / connection. Retried."""

    retry_after: float | None = None  # seconds the provider asked us to wait (Groq sends it on a rate limit)


class DailyCapError(TransientLLMError):
    """The provider's daily token budget for this model is spent. Not retried (it frees up over hours); a call that has
    a fallback model still tries it, because each model has its own daily budget."""


class PermanentLLMError(LLMError):
    """400 / 401 / 404 etc. Never retried."""


class LLMFailure(LLMError):
    """Final failure after retries (error_code LLM_FAILURE)."""


class SchemaValidationFailed(LLMError):
    """Output invalid even after the repair call (error_code SCHEMA_VALIDATION_FAILED)."""


class BudgetExceeded(LLMError):
    """Run budget used up (error_code BUDGET_EXCEEDED)."""


@dataclass
class LLMResult:
    text: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    model: str


class Backend(Protocol):
    async def generate(
        self, model: str, prompt: str, system: str | None, temperature: float | None,
        json_schema: dict[str, Any] | None,
    ) -> tuple[str, int, int]: ...


log = logging.getLogger(__name__)
try:  # the google-genai SDK raises its own httpx2 errors, which are not subclasses of httpx's
    import httpx2

    _NET_ERRORS: tuple[type[BaseException], ...] = (TimeoutError, httpx.TransportError, httpx2.TransportError)
except ImportError:  # pragma: no cover
    _NET_ERRORS = (TimeoutError, httpx.TransportError)
_TRANSIENT_CODES = {408, 429, 500, 502, 503, 504, 529}


class GeminiBackend:
    def __init__(self, api_key: str, timeout_s: float = 120):
        from google import genai
        from google.genai import types

        self._types = types
        self._client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=int(timeout_s * 1000)))

    async def generate(self, model, prompt, system, temperature, json_schema):  # type: ignore[no-untyped-def]
        from google.genai import errors

        cfg = self._types.GenerateContentConfig(
            system_instruction=system, temperature=temperature,
            response_mime_type="application/json" if json_schema else None,
            response_json_schema=json_schema,
        )
        try:
            r = await self._client.aio.models.generate_content(model=model, contents=prompt, config=cfg)
        except errors.APIError as e:
            code = int(getattr(e, "code", 0) or 0)
            cls = TransientLLMError if code in _TRANSIENT_CODES or code >= 500 else PermanentLLMError
            raise cls(f"{code}: {str(e)[:200]}") from e
        except _NET_ERRORS as e:
            raise TransientLLMError(f"{type(e).__name__}: {e}") from e
        u = r.usage_metadata
        return r.text or "", int(getattr(u, "prompt_token_count", 0) or 0), int(
            (getattr(u, "candidates_token_count", 0) or 0) + (getattr(u, "thoughts_token_count", 0) or 0)
        )


GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"


def groq_payload(model: str, prompt: str, system: str | None, temperature: float | None,
                 json_schema: dict[str, Any] | None) -> dict[str, Any]:
    """OpenAI-style chat request. JSON mode guarantees valid JSON, not the schema, so the schema goes into the system
    message and a mismatch falls to the client's one repair call.
    shortcut: json_object mode instead of strict json_schema (only some Groq models support it); upgrade per model."""
    sys_parts = [system] if system else []
    if json_schema:
        sys_parts.append("Respond with ONE JSON object that matches this JSON schema exactly. Output JSON only, no "
                         "prose, no code fences.\nSchema: " + json.dumps(json_schema, separators=(",", ":")))
    msgs = ([{"role": "system", "content": "\n\n".join(sys_parts)}] if sys_parts else []) + [
        {"role": "user", "content": prompt}]
    body: dict[str, Any] = {"model": model, "messages": msgs}
    if temperature is not None:
        body["temperature"] = temperature
    if json_schema:
        body["response_format"] = {"type": "json_object"}
    if model.startswith("openai/gpt-oss"):  # reasoning is on by default and can eat the whole answer (empty JSON, HTTP 400)
        body["reasoning_effort"] = "low"
    return body


class GroqBackend:
    def __init__(self, api_key: str, timeout_s: float = 120):
        self._http = httpx.AsyncClient(timeout=timeout_s, headers={"Authorization": f"Bearer {api_key}"})

    async def generate(self, model, prompt, system, temperature, json_schema):  # type: ignore[no-untyped-def]
        try:
            r = await self._http.post(GROQ_URL, json=groq_payload(model, prompt, system, temperature, json_schema))
        except _NET_ERRORS as e:
            raise TransientLLMError(f"{type(e).__name__}: {e}") from e
        if r.status_code == 400 and (salvaged := salvaged_generation(r.text)):
            return salvaged, 0, 0
        if r.status_code != 200:
            transient = r.status_code in _TRANSIENT_CODES or r.status_code >= 500
            kind = DailyCapError if is_daily_cap(r.status_code, r.text) else TransientLLMError if transient else PermanentLLMError
            err: LLMError = kind(f"{r.status_code}: {r.text[:1500]}")
            if transient and (ra := r.headers.get("retry-after")):
                with contextlib.suppress(ValueError):
                    err.retry_after = float(ra)  # type: ignore[attr-defined]
            raise err
        d = r.json()
        u = d.get("usage") or {}
        return (d["choices"][0]["message"].get("content") or "", int(u.get("prompt_tokens", 0)),
                int(u.get("completion_tokens", 0)))


def is_retryable(e: BaseException) -> bool:
    return isinstance(e, TransientLLMError) and not isinstance(e, DailyCapError)


def is_daily_cap(status: int, body: str) -> bool:
    """Groq names the exhausted window in a 429: "tokens per day (TPD)" or "requests per day (RPD)"."""
    return status == 429 and ("per day" in body or "(TPD)" in body or "(RPD)" in body)


def salvaged_generation(body: str) -> str | None:
    """Groq answers HTTP 400 `json_validate_failed` when its own JSON check fails, and returns the model's text in
    `failed_generation`. That text is usually near-valid, so hand it to the normal parse and repair path instead of
    failing the call. None when the body is anything else or the text is empty.
    shortcut: tokens of the failed call are not counted (the 400 carries no usage)."""
    try:
        err = json.loads(body)["error"]
    except (ValueError, KeyError, TypeError):
        return None
    if isinstance(err, dict) and err.get("code") == "json_validate_failed":
        return (err.get("failed_generation") or "").strip() or None
    return None


# The judge decides what counts as support, so a weaker fallback model must not answer for it: it returned garbled JSON
# and wrong "supports" verdicts in live runs. These purposes wait for the main model (retry-after) and fail instead.
NO_FALLBACK = frozenset({"judge_evidence"})


def fallback_model(s: Settings, tier: str, purpose: str) -> str:
    if purpose in NO_FALLBACK:
        return ""
    return s.llm_model_fast_fallback if tier == "fast" else s.llm_model_fallback


def make_backend(s: Settings) -> Backend:
    if s.llm_provider == "groq":
        if not s.groq_api_key.get_secret_value():
            raise LLMFailure("LLM_PROVIDER=groq but GROQ_API_KEY is empty")
        return GroqBackend(s.groq_api_key.get_secret_value())
    return GeminiBackend(s.gemini_api_key.get_secret_value())


REPAIR_PROMPT = (
    "Your previous output did not match the required JSON schema.\nError: {error}\n\n"
    "Previous output:\n{output}\n\n"
    "Return the SAME content, corrected to match the schema. Do not add or remove facts. Output JSON only."
)
_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$")


class TokenThrottle:
    """Spends a per-model tokens-per-minute budget evenly instead of hitting the provider's 429 and waiting out its
    retry-after. State is shared by every client in the process (the provider's limit is per organisation and model).
    shortcut: the output size is guessed before the call and corrected with the real count after it; a second process
    sharing the same key is not seen (the 429 + retry-after path still covers it)."""

    WINDOW = 60.0
    _used: ClassVar[dict[str, list[list[float]]]] = {}  # model -> [[time, tokens], ...]

    def __init__(self, limit: int, headroom: float = 0.9, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] | None = None):
        import asyncio

        self.limit, self.headroom, self._clock = limit, headroom, clock
        self._sleep = sleep or asyncio.sleep

    async def reserve(self, model: str, tokens: int) -> list[float]:
        """Wait until `tokens` fit in the last minute's budget, then book them. A request bigger than the whole
        budget goes through once the window is empty (it can never fit; the provider decides)."""
        cap = self.limit * self.headroom
        used = self._used.setdefault(model, [])
        while True:
            now = self._clock()
            used[:] = [e for e in used if now - e[0] < self.WINDOW]
            total = sum(e[1] for e in used)
            if total + tokens <= cap or not used:
                entry = [now, float(tokens)]
                used.append(entry)  # booked before any await: concurrent callers see it
                return entry
            over, freed = total + tokens - cap, 0.0
            wait = self.WINDOW
            for e in sorted(used):
                freed += e[1]
                if freed >= over:
                    wait = e[0] + self.WINDOW - now
                    break
            await self._sleep(max(wait, 0.05) + 0.05)

    @staticmethod
    def settle(entry: list[float], actual: int) -> None:
        entry[1] = float(actual)


def estimate_tokens(prompt: str, system: str | None, json_schema: dict[str, Any] | None) -> int:
    """~3.5 characters per token in, plus a guess for the answer (JSON answers are longer)."""
    chars = len(prompt) + len(system or "") + (len(json.dumps(json_schema)) if json_schema else 0)
    return int(chars / 3.5) + (1500 if json_schema else 800)


def _strip_fence(s: str) -> str:
    return _FENCE.sub("", s.strip())


def _unstring(obj: Any) -> Any:
    """Some models (gpt-oss on Groq) put JSON objects inside strings: ["{\\"a\\":1}"] instead of [{"a":1}]. Unwrap
    every string that holds a JSON object/array. shortcut: only tried after a normal validation failure, so a
    legitimate string field that looks like JSON is never altered in a valid output."""
    if isinstance(obj, str):
        s = obj.strip()
        if s[:1] in "{[" and s[-1:] in "}]":
            with contextlib.suppress(ValueError):
                return _unstring(json.loads(s))
        return obj
    if isinstance(obj, list):
        return [_unstring(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _unstring(v) for k, v in obj.items()}
    return obj


def _hoist_fields(schema: type[BaseModel], data: Any) -> Any:
    """gpt-oss sometimes closes a list too late and writes the next top-level fields into it as loose items:
    "sections": [..., "confidence_notes", ":", {...}, "changes_made", ":", []]. Move each `"<name>", ":", <value>` run
    whose name is a schema field missing at the top level back to the top level. Valid output never has that shape."""
    if not isinstance(data, dict):
        return data
    out = dict(data)
    for key, items in data.items():
        if not isinstance(items, list):
            continue
        kept: list[Any] = []
        i = 0
        while i < len(items):
            name = items[i]
            if (isinstance(name, str) and name in schema.model_fields and name not in out and i + 2 < len(items)
                    and items[i + 1] == ":"):
                out[name] = items[i + 2]
                i += 3
                continue
            kept.append(name)
            i += 1
        if len(kept) != len(items):
            out[key] = kept
            log.warning("moved %d field(s) the model wrote inside %r back to the top level", (len(items) - len(kept)) // 3, key)
    return out


def _drop_bad_items(data: Any, err: ValidationError) -> Any | None:
    """gpt-oss sometimes emits one good object and then loose string fragments inside a list ("claim_ref", ":", "K5"...).
    Drop the list items pydantic rejected as "not an object" and keep the rest. None when nothing can be dropped or
    nothing would be left. shortcut: the dropped items' claims are simply not judged (Verification marks them
    "not judged"); re-asking for just those claims is not attempted."""
    if not isinstance(data, dict):
        return None
    bad: dict[str, set[int]] = {}
    for e in err.errors():
        loc = e["loc"]
        if (e["type"] == "model_type" and len(loc) >= 2 and isinstance(loc[0], str) and isinstance(loc[1], int)
                and isinstance(data.get(loc[0]), list)):
            bad.setdefault(loc[0], set()).add(loc[1])
    if not bad:
        return None
    out = dict(data)
    for key, idx in bad.items():
        kept = [x for i, x in enumerate(data[key]) if i not in idx]
        if not kept:
            return None
        out[key] = kept
    log.warning("dropped %d malformed list item(s) from the model output", sum(len(v) for v in bad.values()))
    return out


def parse_model(schema: type[T], raw: str) -> T:
    """Validate `raw` against `schema`; on failure retry with stringified JSON unwrapped and misplaced top-level fields
    moved back, then with malformed list items dropped."""
    raw = _strip_fence(raw)
    try:
        return schema.model_validate_json(raw)
    except ValidationError as first:
        try:
            data = json.loads(raw)
        except ValueError:
            raise first from None
        fixed, err = _hoist_fields(schema, _unstring(data)), first
        if fixed != data:
            try:
                return schema.model_validate(fixed)
            except ValidationError as e2:
                err = e2
        if (pruned := _drop_bad_items(fixed, err)) is not None:
            with contextlib.suppress(ValidationError):
                return schema.model_validate(pruned)
        raise first from None


class LLMClient:
    def __init__(
        self, settings: Settings, *, backend: Backend | None = None, recorder: Recorder | None = None,
        budget_usd: float | None = None, retry_wait: Any = None,
    ):
        self.s = settings
        self.backend = backend or make_backend(settings)
        self.recorder = recorder
        self.budget_usd = budget_usd if budget_usd is not None else settings.run_max_cost_usd
        self.spent_usd = 0.0
        self.calls = 0
        self.tokens_in = 0
        self.tokens_out = 0
        base = wait_exponential_jitter(initial=2, max=20)

        def wait(rs: Any) -> float:  # honour the provider's own "retry in N s" (a per-minute token window) up to 65 s
            ra = getattr(rs.outcome.exception(), "retry_after", None) if rs.outcome else None
            return min(ra + 1, 65.0) if ra else float(base(rs))

        self._wait = retry_wait or wait
        self._attempts = 6 if settings.llm_provider == "groq" else 3  # Groq's limit is per minute: a few waits clear it
        self._throttle = TokenThrottle(settings.llm_tpm_limit) if settings.llm_tpm_limit > 0 else None

    def _model_and_prices(self, tier: Tier) -> tuple[str, float, float]:
        s = self.s
        if tier == "fast":
            return s.llm_model_fast, s.price_fast_in_per_mtok, s.price_fast_out_per_mtok
        return s.llm_model, s.price_in_per_mtok, s.price_out_per_mtok

    async def _generate_with_retry(self, model: str, prompt: str, system: str | None, temp: float | None,
                                   json_schema: dict[str, Any] | None, attempts: int = 0) -> tuple[str, int, int]:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(attempts or self._attempts), wait=self._wait,
            retry=retry_if_exception(is_retryable), reraise=True,
        ):
            with attempt:
                entry = await self._throttle.reserve(model, estimate_tokens(prompt, system, json_schema)) if self._throttle else None
                out, tin, tout = await self.backend.generate(model, prompt, system, temp, json_schema)  # a failed call keeps its estimate booked
                if entry is not None:
                    self._throttle.settle(entry, tin + tout)  # type: ignore[union-attr]
                return out, tin, tout
        raise AssertionError("unreachable")  # pragma: no cover

    async def _call(
        self, prompt: str, *, purpose: str, tier: Tier, system: str | None, temperature: float | None,
        json_schema: dict[str, Any] | None, policy: str | None = None,
    ) -> LLMResult:
        if self.spent_usd >= self.budget_usd:  # checked BEFORE the call
            raise BudgetExceeded(f"spent ${self.spent_usd:.4f} >= budget ${self.budget_usd:.2f}")
        model, p_in, p_out = self._model_and_prices(tier)
        sent_temp = temperature if (self.s.llm_send_temperature and temperature is not None) else None
        t0 = time.monotonic()
        row: dict[str, Any] = {
            "purpose": purpose, "model": model, "temperature": sent_temp, "prompt_tokens": 0,
            "completion_tokens": 0, "cost_usd": 0.0, "success": True, "error": None,
        }
        fb = fallback_model(self.s, tier, policy or purpose)  # a repair follows its original call's policy
        try:
            try:
                # no fallback: concurrent calls must share one model's per-minute budget, so wait several minutes for it
                out, tin, tout = await self._generate_with_retry(model, prompt, system, sent_temp, json_schema,
                                                                 attempts=0 if fb else self._attempts * 5)
            except TransientLLMError as e:
                if not fb or fb == model:
                    raise
                log.warning("model %s still unavailable (%s); falling back to %s", model, e, fb)
                model = row["model"] = fb  # the ledger records the model that actually answered
                out, tin, tout = await self._generate_with_retry(model, prompt, system, sent_temp, json_schema)
        except LLMError as e:
            row.update(success=False, error=str(e)[:500], latency_ms=int((time.monotonic() - t0) * 1000))
            await self._record(row)
            raise LLMFailure(str(e)) from e
        cost = (tin * p_in + tout * p_out) / 1_000_000
        self.spent_usd += cost
        self.calls += 1
        self.tokens_in += tin
        self.tokens_out += tout
        row.update(prompt_tokens=tin, completion_tokens=tout, cost_usd=cost,
                   latency_ms=int((time.monotonic() - t0) * 1000))
        await self._record(row)
        return LLMResult(out, tin, tout, cost, model)

    async def _record(self, row: dict[str, Any]) -> None:
        if self.recorder:
            await self.recorder(row)

    async def complete(
        self, prompt: str, *, purpose: str, tier: Tier = "main", system: str | None = None,
        temperature: float | None = None,
    ) -> LLMResult:
        return await self._call(prompt, purpose=purpose, tier=tier, system=system, temperature=temperature,
                                json_schema=None)

    async def complete_json(
        self, schema: type[T], prompt: str, *, purpose: str, tier: Tier = "main", system: str | None = None,
        temperature: float | None = None,
    ) -> T:
        js = schema.model_json_schema()
        res = await self._call(prompt, purpose=purpose, tier=tier, system=system, temperature=temperature,
                               json_schema=js, policy=purpose)
        try:
            return parse_model(schema, res.text)
        except ValidationError as e:
            repair = REPAIR_PROMPT.format(error=str(e)[:1500], output=res.text[:6000])
        res2 = await self._call(repair, purpose="repair", tier=tier, system=system, temperature=temperature,
                                json_schema=js, policy=purpose)
        try:
            return parse_model(schema, res2.text)
        except ValidationError as e:
            raise SchemaValidationFailed(f"{schema.__name__}: {str(e)[:500]} | output starts: {res2.text[:400]!r}") from e


def make_db_recorder(sessionmaker: Any, run_id: uuid.UUID, trace_id: Callable[[], int | None] = lambda: None) -> Recorder:
    """Ledger recorder writing every call to llm_calls."""

    async def record(row: dict[str, Any]) -> None:
        async with sessionmaker() as s:
            await s.execute(
                text(
                    "INSERT INTO llm_calls (run_id, trace_id, purpose, model, temperature, prompt_tokens, "
                    "completion_tokens, latency_ms, cost_usd, success, error) VALUES "
                    "(:run_id, :trace_id, :purpose, :model, :temperature, :prompt_tokens, :completion_tokens, "
                    ":latency_ms, :cost_usd, :success, :error)"
                ),
                {"run_id": run_id, "trace_id": trace_id(), "latency_ms": row.get("latency_ms"),
                 "error": redact(row["error"]) if row["error"] else None,
                 **{k: row[k] for k in ("purpose", "model", "temperature", "prompt_tokens",
                                         "completion_tokens", "cost_usd", "success")}},
            )
            await s.commit()

    return record


def dumps(obj: Any) -> str:
    """Compact JSON for embedding data in prompts."""
    return json.dumps(obj, ensure_ascii=False, default=str)
