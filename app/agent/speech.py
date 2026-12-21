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

from app.agent.i18n import KO_NAMES
from app.market.mock import NAMES, STOCKS

_URL = re.compile(r"(https?://|www\.)\S+", re.IGNORECASE)
_MD = re.compile(r"[*_#`>\[\]|~]")
_SPACES = re.compile(r"[ \t]{2,}")

_DOLLARS = re.compile(r"\$(\d{1,3}(?:,\d{3})*|\d+)(?:\.(\d{1,2}))?\b")
_PERCENT = re.compile(r"(?<![\w.])([+\-−])?(\d+(?:\.\d+)?)\s?%")
# Stock tickers plus the two market ETFs; sector ETFs are rarely said aloud.
_SPOKEN_NAMES = {t: NAMES[t] for t in (*STOCKS, "SPY", "QQQ") if NAMES[t] != t}
_SPOKEN_NAMES.update({"SPY": "the S and P 500", "QQQ": "the Nasdaq 100"})
# Korean text glues particles to words ("NVDA는", "$134.49예요"), and \b treats Hangul as a word
# character, so these patterns look only at Latin letters and digits around the match.
_TICKER_KO = re.compile(r"(?<![A-Za-z])(" + "|".join(sorted(KO_NAMES, key=len, reverse=True)) + r")(?![A-Za-z])")
_DOLLARS_KO = re.compile(r"\$(\d{1,3}(?:,\d{3})*|\d+)(?:\.(\d{1,2}))?(?!\d)")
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


def normalize_ko(text: str) -> str:
    """Korean calls: "$134.49" -> "134.49달러", "-6.2%" -> "6.2퍼센트 하락", NVDA -> 엔비디아.
    Korean TTS reads digits well, so numbers stay digits."""
    def dollars(m: re.Match) -> str:
        cents = (m.group(2) or "").ljust(2, "0") if m.group(2) else ""
        return f"{m.group(1)}{'.' + cents if cents and cents != '00' else ''}달러"

    def percent(m: re.Match) -> str:
        value = f"{float(m.group(2)):.1f}".rstrip("0").rstrip(".")
        word = {"+": " 상승", "-": " 하락", "−": " 하락"}.get(m.group(1) or "", "")
        return f"{value}퍼센트{word}"

    text = _DOLLARS_KO.sub(dollars, text)
    text = _PERCENT.sub(percent, text)
    return _TICKER_KO.sub(lambda m: KO_NAMES[m.group(1)], text)


def clean(text: str, before: str = "", lang: str = "en") -> str:
    text = _URL.sub("", text)
    text = _MD.sub("", text)
    text = text.replace("\n", " ")
    return _SPACES.sub(" ", normalize_ko(text) if lang == "ko" else normalize(text, before))


class SpeechFilter:
    def __init__(self, lang: str = "en") -> None:
        self.lang = lang
        self._buf = ""
        self._said = ""   # tail of what was already released, for context

    def _release(self, text: str) -> str:
        out = clean(text, self._said, self.lang)
        self._said = (self._said + out)[-40:]
        return out

    def feed(self, chunk: str) -> str:
        self._buf += chunk
        cut = max(self._buf.rfind(" "), self._buf.rfind("\n"))
        if cut < 0:
            return ""
        ready, self._buf = self._buf[: cut + 1], self._buf[cut + 1:]
        return self._release(ready)

    def flush(self) -> str:
        out, self._buf = self._release(self._buf), ""
        return out
