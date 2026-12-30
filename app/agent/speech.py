"""Make streamed LLM text safe and consistent to speak.

Tokens arrive in arbitrary chunks, so a URL, a markdown marker or a number like
"$132.66" can be split across chunks. We hold back the trailing partial word until
we see whitespace, then clean and normalize complete words only.

Normalization lives here, not in the prompt, so speech is the same every time:
- "$132.66"  -> "132 dollars and 66 cents"   ("$132.00" -> "132 dollars")
- "-6.24%"   -> "down 6.2 percent", and "fell -6.24%" -> "fell 6.2 percent"
- "NVDA"     -> "Nvidia"                     (TTS would otherwise spell the letters)
"""
import re

from app.fiction import to_fiction
from app.market.mock import NAMES, STOCKS

_URL = re.compile(r"(https?://|www\.)\S+", re.IGNORECASE)
_TAG = re.compile(r"</?[a-zA-Z!][^<>]{0,80}>|\[(?:\w+ )?(?:pause|laughs?|sighs?|music|beep|silence|break|breath)\](?!\()", re.I)      # never spoken, never a gap in a number
_OPEN_TAG = re.compile(r"\S*(?:<[/a-zA-Z!][^<>]{0,80}|\[\w{0,12} ?\w{0,12})$")
_MD = re.compile(r"[*_#`<>\[\]|~]")
_SPACES = re.compile(r"[ \t]{2,}")
_ODD_SPACES = re.compile(r"[\u00a0\u2000-\u200a\u202f\u3000]")
_INVISIBLE = re.compile("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")      # they could split a word or a number

_DOLLARS = re.compile(r"\$(\d{1,3}(?:,\d{3})*|\d+)(?:\.(\d{1,2}))?\b")
_PERCENT = re.compile(r"(?<![\w.])([+\-−])?(\d+(?:\.\d+)?)\s?%")
# Stock tickers plus the two market ETFs; sector ETFs are rarely said aloud.
_SPOKEN_NAMES = {t: NAMES[t] for t in (*STOCKS, "SPY", "QQQ") if NAMES[t] != t}
_SPOKEN_NAMES.update({"SPY": "the S and P 500", "QQQ": "the Nasdaq 100"})
_TICKER = re.compile(r"\b(" + "|".join(sorted(_SPOKEN_NAMES, key=len, reverse=True)) + r")\b")


def _dollars(m: re.Match) -> str:
    whole, cents = m.group(1), int((m.group(2) or "0").ljust(2, "0"))
    unit = "dollar" if whole == "1" else "dollars"
    return f"{whole} {unit} and {cents} cents" if cents else f"{whole} {unit}"


_DIRECTION = re.compile(r"\b(up|down|rose|rise|rises|fell|fall|falls|gained|gains|lost|loses|dropped|drops|"
                        r"drop|declined|slid|jumped|climbed|by)\s+$", re.IGNORECASE)


def normalize(text: str, before: str = "") -> str:
    """`before` is text already spoken, so "down " in an earlier chunk still counts."""
    def percent(m: re.Match) -> str:
        # A sign becomes "up"/"down" unless a word like "fell" already says the direction.
        said = _DIRECTION.search(before + m.string[: m.start()])
        word = "" if said or not m.group(1) else ("up " if m.group(1) == "+" else "down ")
        value = f"{float(m.group(2)):.1f}".rstrip("0").rstrip(".")
        return f"{word}{value} percent"

    text = _DOLLARS.sub(_dollars, text)
    text = _PERCENT.sub(percent, text)
    return _TICKER.sub(lambda m: _SPOKEN_NAMES[m.group(1)], text)


def clean(text: str, before: str = "") -> str:
    text = _URL.sub("", text)
    text = _MD.sub("", _TAG.sub("", text))
    text = text.replace("\n", " ")
    return to_fiction(_SPACES.sub(" ", normalize(text, before)))


class SpeechFilter:
    def __init__(self) -> None:
        self._buf = ""
        self._said = ""   # tail of what was already released, for context

    def _release(self, text: str) -> str:
        out = clean(text, self._said)
        self._said = (self._said + out)[-40:]
        return out

    def feed(self, chunk: str) -> str:
        self._buf += _INVISIBLE.sub("", _ODD_SPACES.sub(" ", chunk))
        cut = max(self._buf.rfind(" "), self._buf.rfind("\n"))
        if cut < 0:
            return ""
        if (m := _OPEN_TAG.search(self._buf[: cut + 1])) is not None:       # a tag that isn't closed yet
            cut = m.start() - 1
            if cut < 0:
                return ""
        ready, self._buf = self._buf[: cut + 1], self._buf[cut + 1:]
        return self._release(ready)

    def flush(self) -> str:
        out, self._buf = self._release(self._buf), ""
        return out
