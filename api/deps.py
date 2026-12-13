"""Authentication (hashed API keys), the per-key rate limit and request-scoped helpers."""
import hashlib
import hmac
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass

from fastapi import Request
from sqlalchemy import text

from api.errors import ApiError


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


@dataclass
class Caller:
    key_id: uuid.UUID
    name: str
    rate_limit: int


class RateLimiter:
    """In-memory sliding window per key. shortcut: one process only (docs/API.md section 2); Redis with V2 workers."""

    def __init__(self) -> None:
        self._hits: dict[uuid.UUID, deque[float]] = defaultdict(deque)

    def check(self, caller: Caller, now: float | None = None) -> tuple[int, float | None, int]:
        """Record a hit; return (remaining, retry_after, reset_seconds). retry_after is None when allowed."""
        now = time.monotonic() if now is None else now
        q = self._hits[caller.key_id]
        while q and now - q[0] >= 60:
            q.popleft()
        if len(q) >= caller.rate_limit:
            return 0, 60 - (now - q[0]), int(60 - (now - q[0])) + 1
        q.append(now)
        return caller.rate_limit - len(q), None, int(60 - (now - q[0])) + 1


async def authenticate(request: Request) -> Caller:
    key = request.headers.get("x-api-key")
    if not key and request.url.path.endswith("/stream") and request.app.state.settings.allow_query_api_key:
        key = request.query_params.get("api_key")  # browsers' EventSource cannot set headers (off by default)
    if not key:
        raise ApiError(401, "UNAUTHORIZED", "missing X-API-Key header")
    digest = hash_key(key)
    sm = request.app.state.sessionmaker
    async with sm() as s:
        row = (await s.execute(text("SELECT id, name, key_hash, rate_limit_per_min, revoked_at FROM api_keys "
                                    "WHERE key_hash = :h"), {"h": digest})).mappings().first()
        if row is None or not hmac.compare_digest(row["key_hash"], digest):
            raise ApiError(401, "UNAUTHORIZED", "invalid API key")
        if row["revoked_at"] is not None:
            raise ApiError(401, "KEY_REVOKED", "this API key has been revoked")
        await s.execute(text("UPDATE api_keys SET last_used_at = now() WHERE id = :i"), {"i": row["id"]})
        await s.commit()
    caller = Caller(row["id"], row["name"], row["rate_limit_per_min"])
    request.state.caller = caller
    return caller


async def rate_limited(request: Request) -> Caller:
    """Auth + the POST rate limit."""
    caller = await authenticate(request)
    remaining, retry, reset = request.app.state.limiter.check(caller)
    request.state.rate = (caller.rate_limit, remaining, reset)
    if retry is not None:
        raise ApiError(429, "RATE_LIMITED", f"more than {caller.rate_limit} requests per minute",
                       headers={"Retry-After": str(int(retry) + 1), "X-RateLimit-Limit": str(caller.rate_limit),
                                "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)})
    return caller
