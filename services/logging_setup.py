"""JSON logging with a run_id contextvar and secret redaction."""
import json
import logging
import re
from contextvars import ContextVar

run_id_var: ContextVar[str | None] = ContextVar("run_id", default=None)

# Google (AIza...), Groq (gsk_...), OpenAI/Anthropic-style (sk-...), Tavily (tvly-...), provider organisation ids (org_...)
_SECRET = re.compile(r"(AIza[0-9A-Za-z_\-]{20,}|gsk_[0-9A-Za-z]{20,}|sk-[0-9A-Za-z_\-]{10,}|tvly-[0-9A-Za-z_\-]{8,}"
                     r"|org_[0-9A-Za-z]{16,})")
_KV = re.compile(r"(?i)((?:api[_-]?key|password|token|secret)[\"']?\s*[=:]\s*[\"']?)([^\s\"',&]+)")


def redact(text: str) -> str:
    return _KV.sub(r"\1[REDACTED]", _SECRET.sub("[REDACTED]", text))


def redact_json(dumped: str) -> str:
    """Key patterns only (letters, digits, _ and -), so a JSON document stays valid; the key=value rule could cut a
    string at an escaped quote."""
    return _SECRET.sub("[REDACTED]", dumped)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "run_id": run_id_var.get(),
            "msg": redact(record.getMessage()),
        }
        for k in ("agent", "event"):
            if hasattr(record, k):
                payload[k] = getattr(record, k)
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload)


class RedactFilter(logging.Filter):
    """For loggers with their own handlers (uvicorn's access log prints the request line, query string included)."""

    def filter(self, record: logging.LogRecord) -> bool:
        # keep the args' shape: uvicorn's AccessFormatter unpacks them (client, method, path, version, status)
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(redact(a) if isinstance(a, str) else a for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: redact(v) if isinstance(v, str) else v for k, v in record.args.items()}
        return True


def setup_logging(level: str = "INFO") -> None:
    """Idempotent: adds one JSON handler to the root logger (keeping others, e.g. pytest's) and redacts uvicorn's logs."""
    root = logging.getLogger()
    if not any(isinstance(h.formatter, JsonFormatter) for h in root.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        root.addHandler(handler)
    root.setLevel(level)
    for name in ("uvicorn.access", "uvicorn.error"):
        lg = logging.getLogger(name)
        if not any(isinstance(f, RedactFilter) for f in lg.filters):
            lg.addFilter(RedactFilter())
