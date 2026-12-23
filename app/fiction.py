"""Made-up company names (FICTIONAL_COMPANIES=true), for recording the demo video.

The hackathon rules don't allow other companies' trademarks in the video, and saying "Nvidia"
is one. Inside, the app keeps using its usual symbols; names are swapped only at the edges:
- what the caller says      from_fiction()  (made-up name -> real, so everything still matches)
- what the model reads      to_fiction()    (prompt, data and history hold no real name)
- what is spoken or shown   to_fiction()    (clean() in app/agent/speech.py, pages, email)

The names are plain English words, so speech recognition hears them. They were made up here, not
cleared as trademarks.
"""
import json
import re

from app.config import get_settings
from app.market.mock import NAMES as REAL_NAMES

NAMES = {
    "AAPL": "Harbor Devices", "NVDA": "Summit Chips", "MSFT": "Cedar Software", "GOOGL": "Lantern Search",
    "AMZN": "Willow Market", "META": "Pebble Social", "TSLA": "Meadow Motors", "NFLX": "Maple Streaming",
    "AMD": "Canyon Processors", "JPM": "Stonebridge Bank", "SPY": "Big 500", "QQQ": "Tech 100",
}
_ALSO = {"Google": "GOOGL", "Facebook": "META", "S and P 500": "SPY", "S&P 500": "SPY", "S and P": "SPY", "S&P": "SPY",
         "Nasdaq 100": "QQQ", "Nasdaq": "QQQ"}
_TO = {**{s: s for s in NAMES}, **{REAL_NAMES[s]: s for s in NAMES if s not in ("SPY", "QQQ")}, **_ALSO}
_TO_RE = re.compile(r"(?<![\w&])(" + "|".join(re.escape(k) for k in sorted(_TO, key=len, reverse=True)) + r")(?!\w)")
_SPOKEN_REAL = {**REAL_NAMES, "SPY": "S and P 500", "QQQ": "Nasdaq 100"}
# "Summit Chips" or just "Summit"; an index only by its full name.
_FROM = {v.lower(): k for k, v in NAMES.items()} | {v.split()[0].lower(): k for k, v in NAMES.items()
                                                    if k not in ("SPY", "QQQ")}
_FROM_RE = re.compile(r"\b(" + "|".join(re.escape(k) for k in sorted(_FROM, key=len, reverse=True)) + r")\b", re.I)


def enabled() -> bool:
    return get_settings().fictional_companies


def to_fiction(text: str) -> str:
    return _TO_RE.sub(lambda m: NAMES[_TO[m[1]]], text) if enabled() else text


def from_fiction(text: str) -> str:
    return _FROM_RE.sub(lambda m: _SPOKEN_REAL[_FROM[m[1].lower()]], text) if enabled() else text


def data_to_fiction(data: dict) -> dict:
    """A tool result, as the model may see it."""
    return json.loads(to_fiction(json.dumps(data))) if enabled() else data


def args_from_fiction(args: dict) -> dict:
    return {k: from_fiction(v) if isinstance(v, str) else v for k, v in (args or {}).items()} if enabled() else args
