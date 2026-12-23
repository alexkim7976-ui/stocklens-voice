"""Live captions for the dashboard: what is being said on the OWNER's own calls right now.

In memory only: never written to the database, the log or a file, and dropped the moment the
call ends. Guests' calls are never started here, so nobody can listen in on a caller.
"""
import time
from collections import deque

MAX_LINES = 200
CALLS: dict[str, dict] = {}


def start(call_sid: str, mode: str, greeting: str) -> None:
    CALLS[call_sid] = {"mode": mode, "started_at": time.time(), "lines": deque(maxlen=MAX_LINES)}
    if greeting:
        agent(call_sid, None, greeting)
        close_line(call_sid)


def caller(call_sid: str, text: str) -> None:
    if (c := CALLS.get(call_sid)) is not None:
        c["lines"].append({"who": "caller", "text": text, "cut": False})


def agent(call_sid: str, gen: int | None, token: str) -> None:
    """One streamed piece of a reply; pieces of the same reply join into one line."""
    c = CALLS.get(call_sid)
    if c is None or not token:
        return
    last = c["lines"][-1] if c["lines"] else None
    if last is not None and last["who"] == "agent" and last.get("open") and last.get("gen") == gen:
        last["text"] += token
    else:
        c["lines"].append({"who": "agent", "text": token, "cut": False, "open": True, "gen": gen})


def close_line(call_sid: str) -> None:
    c = CALLS.get(call_sid)
    if c is not None and c["lines"]:
        c["lines"][-1]["open"] = False


def cut(call_sid: str) -> None:
    """The caller talked over the agent."""
    c = CALLS.get(call_sid)
    for line in reversed(c["lines"] if c else ()):
        if line["who"] == "agent":
            line["cut"], line["open"] = True, False
            return


def end(call_sid: str) -> None:
    CALLS.pop(call_sid, None)


def snapshot() -> list[dict]:
    return [{"id": "…" + sid[-6:], "mode": c["mode"], "started_at": c["started_at"],
             "lines": [{k: line[k] for k in ("who", "text", "cut")} for line in c["lines"]]}
            for sid, c in CALLS.items()]
