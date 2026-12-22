"""Journaux JSON structurés, avec identifiants de requête/session et masquage automatique des secrets."""
from __future__ import annotations

import contextvars
import json
import logging
import re
import sys
import time
from typing import Iterable

request_id_var: contextvars.ContextVar = contextvars.ContextVar("request_id", default="-")
session_id_var: contextvars.ContextVar = contextvars.ContextVar("session_id", default="-")

_SECRETS: set = set()
_PATTERNS = [
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:api[_-]?key|token|secret|password|authorization)[\"']?\s*[:=]\s*[\"']?)[^\s\"',}]{6,}"), r"\1[REDACTED]"),
]


def register_secrets(values: Iterable[str]) -> None:
    for v in values:
        v = (v or "").strip()
        if len(v) >= 6:
            _SECRETS.add(v.split(":", 1)[1] if ":" in v and len(v.split(":", 1)[1]) >= 6 else v)


def redact(text: str) -> str:
    if not text:
        return text
    for s in _SECRETS:
        if s in text:
            text = text.replace(s, "[REDACTED]")
    for rx, rep in _PATTERNS:
        text = rx.sub(rep, text)
    return text


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "level": record.levelname, "logger": record.name,
            "msg": redact(record.getMessage()),
            "request_id": request_id_var.get(), "session_id": session_id_var.get(),
        }
        extra = getattr(record, "fields", None)
        if isinstance(extra, dict):
            for k, v in extra.items():
                payload[k] = redact(v) if isinstance(v, str) else v
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, "_mce", False):
            root.removeHandler(h)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler._mce = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    root.setLevel(getattr(logging, level, logging.INFO))
    logging.getLogger("werkzeug").setLevel(logging.WARNING)


def log_fields(logger: logging.Logger, level: int, msg: str, **fields) -> None:
    logger.log(level, msg, extra={"fields": fields})
