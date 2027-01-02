"""Structured, privacy-aware logging: one JSON object per line, phone numbers masked."""
import json
import logging
import re
import sys
import time
import traceback
from collections import deque


def mask_phone(p: str | None) -> str:
    if not p or len(p) < 6:
        return "***"
    return p[:2] + "*" * (len(p) - 6) + p[-4:]


# A number inside someone else's text (a Twilio error, a traceback), plain or URL-encoded.
_NUMBER = re.compile(r"(?<!\w)(\+|%2B)(\d{8,15})(?!\d)")
_JOB = re.compile(r"(\bjob=)[\w-]+")
# A secret someone put in an address by mistake.
_IN_ADDRESS = re.compile(r"([?&](?:token|authorization|key|secret|password|code|pin)=)[^&\s\"]+", re.I)


def redact(text: str) -> str:
    """The last line of defense: whatever the message was built from, no full phone number and no
    call-job token reaches the log."""
    text = _IN_ADDRESS.sub(r"\1***", text)
    return _JOB.sub(r"\1***", _NUMBER.sub(lambda m: mask_phone("+" + m[2]), text))


def brief(e: BaseException) -> str:
    """What went wrong and where in our code, for a log line. Never the message: it can hold a caller's words or number."""
    at = [f for f in traceback.extract_tb(e.__traceback__) if "/app/" in f.filename]
    code = getattr(e, "code", None) or getattr(e, "status", None)
    return (type(e).__name__ + (f" {code}" if isinstance(code, int) else "")
            + (f" at {at[-1].filename.rsplit('/', 1)[-1]}:{at[-1].lineno}" if at else ""))


TROUBLE: deque[str] = deque(maxlen=50)         # errors of ours that a call or a page survived. The tests want none.


def survived(e: BaseException) -> str:
    """Remember it and return what may be logged about it."""
    TROUBLE.append(brief(e))
    return TROUBLE[-1]


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {"t": round(time.time(), 3), "level": record.levelname, "logger": record.name,
                "msg": redact(record.getMessage())}
        extra = getattr(record, "fields", None)
        if extra:
            data.update(extra)
        if record.exc_info:
            data["exc"] = redact(self.formatException(record.exc_info))
        # default=str: an encapsulated value (PhoneNumber, CallerWords) logs its
        # masked str() form instead of crashing the log line.
        return json.dumps(data, ensure_ascii=False, default=str).encode("utf-8", "backslashreplace").decode()     # half a character


def setup_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    # The web server's own lines (each request's path) go through the same formatter.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).handlers[:] = []
        logging.getLogger(name).propagate = True


def log_event(logger: logging.Logger, msg: str, **fields) -> None:
    logger.info(msg, extra={"fields": fields})
