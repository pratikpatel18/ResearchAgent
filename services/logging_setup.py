"""JSON logging with a run_id contextvar and secret redaction."""
import json
import logging
import re
from contextvars import ContextVar

run_id_var: ContextVar[str | None] = ContextVar("run_id", default=None)

# Google (AIza...), OpenAI/Anthropic-style (sk-...), Tavily (tvly-...), long hex/base64 after key=
_SECRET = re.compile(r"(AIza[0-9A-Za-z_\-]{20,}|sk-[0-9A-Za-z_\-]{10,}|tvly-[0-9A-Za-z_\-]{8,})")
_KV = re.compile(r"(?i)((?:api[_-]?key|password|token|secret)[\"']?\s*[=:]\s*[\"']?)([^\s\"',&]+)")


def redact(text: str) -> str:
    return _KV.sub(r"\1[REDACTED]", _SECRET.sub("[REDACTED]", text))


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


def setup_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
