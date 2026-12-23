"""Structured, privacy-aware logging: one JSON object per line, phone numbers masked."""
import json
import logging
import sys
import time


def mask_phone(p: str | None) -> str:
    if not p or len(p) < 6:
        return "***"
    return p[:2] + "*" * (len(p) - 6) + p[-4:]


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {"t": round(time.time(), 3), "level": record.levelname, "logger": record.name,
                "msg": record.getMessage()}
        extra = getattr(record, "fields", None)
        if extra:
            data.update(extra)
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        # default=str: an encapsulated value (PhoneNumber, CallerWords) logs its
        # masked str() form instead of crashing the log line.
        return json.dumps(data, ensure_ascii=False, default=str)


def setup_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)


def log_event(logger: logging.Logger, msg: str, **fields) -> None:
    logger.info(msg, extra={"fields": fields})
