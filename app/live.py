"""Live captions, in two places: the owner's dashboard shows the OWNER's own calls, and the browser call
page shows a visitor their OWN call, which they read with a key that only their page was given.

In memory only: never written to the database, the log or a file, and dropped the moment the
call ends. A guest's words never reach the dashboard, and phone calls from guests are never started
here at all, so nobody can listen in on a caller.
"""
import hmac
import time
from collections import OrderedDict, deque

from app.privacy import keyed

MAX_LINES = 200
CALLS: dict[str, dict] = {}
MAX_EXPECTED = 200
_EXPECTED: OrderedDict[str, str] = OrderedDict()     # call_sid -> key, until its conversation connects


def captions_key(identity: str) -> str:
    """Handed to the page together with its call token. Made from a server secret, so knowing or
    guessing an identity doesn't open its captions."""
    return keyed("captions", identity).removeprefix("captions:")


def expect(call_sid: str, key: str) -> None:
    """Decided at the signed webhook, where Twilio says which page is calling."""
    _EXPECTED[call_sid] = key
    while len(_EXPECTED) > MAX_EXPECTED:
        _EXPECTED.popitem(last=False)


def start_for_page(call_sid: str, mode: str, greeting: str) -> None:
    key = _EXPECTED.pop(call_sid, None)
    if key is not None:
        start(call_sid, mode, greeting, key)


def for_page(key: str) -> dict:
    """The visitor's own call: what was said so far, or nothing."""
    for c in CALLS.values():
        if c["key"] and hmac.compare_digest(c["key"].encode(), key.encode()):
            return {"live": True, "lines": _lines(c)}
    return {"live": False, "lines": []}


def _lines(c: dict) -> list[dict]:
    return [{k: line[k] for k in ("who", "text", "cut")} for line in c["lines"]]


def start(call_sid: str, mode: str, greeting: str, key: str | None = None) -> None:
    CALLS[call_sid] = {"mode": mode, "started_at": time.time(), "lines": deque(maxlen=MAX_LINES), "key": key}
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
    last = _last_said(c)
    if last is not None and last["who"] == "agent" and last.get("open") and last.get("gen") == gen:
        last["text"] += token
    else:
        c["lines"].append({"who": "agent", "text": token, "cut": False, "open": True, "gen": gen})


def close_line(call_sid: str) -> None:
    if (c := CALLS.get(call_sid)) is not None and (last := _last_said(c)) is not None:
        last["open"] = False


def _last_said(c: dict) -> dict | None:
    """The newest line somebody said (notes about the app may come between the pieces of an answer)."""
    return next((x for x in reversed(c["lines"]) if x["who"] != "tech"), None)


def tech(call_sid: str, text: str) -> None:
    """What the app is doing (app/behind.py). For the visitor's own page only, not the dashboard."""
    c = CALLS.get(call_sid)
    if c is not None and c["key"] is not None:
        c["lines"].append({"who": "tech", "text": text, "cut": False})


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
    """For the owner's dashboard: the owner's calls only."""
    return [{"id": "…" + sid[-6:], "mode": c["mode"], "started_at": c["started_at"], "lines": _lines(c)}
            for sid, c in CALLS.items() if c["key"] is None]
