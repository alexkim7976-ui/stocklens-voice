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
import unicodedata

from app.fiction import to_fiction
from app.market.mock import NAMES, STOCKS

_URL = re.compile(r"(https?://|www\.)\S+", re.IGNORECASE)
_TAG = re.compile(r"</?[a-zA-Z!][^<>]{0,80}>|\[(?:\w+ )?(?:pause|laughs?|sighs?|music|beep|silence|break|breath)\](?!\()", re.I)      # never spoken, never a gap in a number
_OPEN_TAG = re.compile(r"\S*(?:<[/a-zA-Z!][^<>]{0,80}|\[\w{0,12} ?\w{0,12})$")
_MD = re.compile(r"[*_#`<>\[\]|~]")
_SPACES = re.compile(r"[ \t]{2,}")
_ODD_SPACES = re.compile(r"[\u00a0\u2000-\u200a\u202f\u3000]")
_INVISIBLE = re.compile("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")      # they could split a word or a number

# Letters of other alphabets that look like ours. The voice may read them as ours, and the checks behind this must see what it says.
_LOOKALIKES = str.maketrans(
    "\u0430\u0435\u043e\u0440\u0441\u0443\u0445\u0456\u0458\u0455\u0501\u04bb\u051b\u051d\u0432\u043a\u043c\u043d\u0442\u0433\u0410\u0412\u0415\u041a\u041c\u041d\u041e\u0420\u0421\u0422\u0425\u0423\u0406\u0408\u0405"
    "\u03b1\u03bf\u03c1\u03bd\u03c5\u03b9\u03ba\u03c4\u03b5\u03c7\u0391\u0392\u0395\u0396\u0397\u0399\u039a\u039c\u039d\u039f\u03a1\u03a4\u03a5\u03a7\u0131\u0261\u066a\u2044\u2212\u2010\u2011\u1d00\u0299\u1d04\u1d05\u1d07\u0274\u1d0f\u1d18\u0280\ua731\u1d1b\u1d1c\u028f",
    "aeopcyxijsdhqwbkmhtrABEKMHOPCTXYIJSaopvuiktexABEZHIKMNOPTYXig%/---abcdenoprstuy")
_SPELLED = re.compile(r"(?<![\w'&])[A-Za-z]( - |\. |[ .\-_])(?:[A-Za-z]\1)+[A-Za-z](?![\w'&])\.?")          # "B U Y", "c-a-r-d"
_SPELLING = re.compile(r"(?<!\S)(?!(?:[aAiI]) $)[A-Za-z][.\-]?(?: [A-Za-z][.\-]?)*\s$")                  # may go on: wait for the next letter
_OTHER_MONEY = {"\u20ac": "euros", "\u00a3": "pounds", "\u00a5": "yen", "\u20b9": "rupees", "\u20a9": "won", "\u20bf": "bitcoin"}
_MONEY = re.compile(r"([\u20ac\u00a3\u00a5\u20b9\u20a9\u20bf]) ?(\d[\d,]*(?:\.\d+)?)")


def our_letters(text: str) -> str:
    """The voice speaks English. Other ways to write the same letters become ours; what it couldn't read is left out."""
    if text.isascii():
        return text
    text = re.sub(r"(\d)?([\u00bc-\u00be\u2150-\u215e])", lambda m: f"{m[1]}{unicodedata.numeric(m[2]):.2f}".replace("0.", ".", 1) if m[1] else m[2], text)
    text = unicodedata.normalize("NFKC", text).translate(_LOOKALIKES)
    out = []
    for ch in text:
        if ord(ch) < 0x250 or 0x2010 <= ord(ch) <= 0x20BF:
            out.append(ch)
        elif (n := unicodedata.digit(ch, None)) is not None:
            out.append(str(n))
        elif unicodedata.combining(ch) == 0 and ch.isspace():
            out.append(" ")
    return "".join(out)


_DOLLARS = re.compile(r"(?<![\w.])([-\u2212])?\$([-\u2212])?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(?:(?: ?(thousand|million|billion|trillion)|([KMBT]))\b|\b)", re.I)
_BIG = {"k": "thousand", "m": "million", "b": "billion", "t": "trillion"}
_HALF_AMOUNT = re.compile(r"[-\u2212]?\$[-\u2212]?[\d.,]*\d\s$")                   # "$3.5 " may go on with "trillion"
_PERCENT = re.compile(r"(?<![\w.])([+\-−])?(\d+(?:\.\d+)?)\s?%")
# Stock tickers plus the two market ETFs; sector ETFs are rarely said aloud.
_SPOKEN_NAMES = {t: NAMES[t] for t in (*STOCKS, "SPY", "QQQ") if NAMES[t] != t}
_SPOKEN_NAMES.update({"SPY": "the S and P 500", "QQQ": "the Nasdaq 100"})
_TICKER = re.compile(r"\b(" + "|".join(sorted(_SPOKEN_NAMES, key=len, reverse=True)) + r")\b")


def _dollars(m: re.Match) -> str:
    minus = "minus " if m[1] or m[2] else ""
    if m[5] or m[6]:
        return f"{minus}{m[3]}{'.' + m[4] if m[4] else ''} {(m[5] or _BIG[m[6].lower()]).lower()} dollars"
    if len(m[4] or "") > 2:
        whole, _, rest = f"{float(m[3].replace(',', '') + '.' + m[4]):.2f}".partition(".")
    else:
        whole, rest = m[3], m[4] or "0"
    cents = int(rest.ljust(2, "0"))
    unit = "dollar" if whole == "1" else "dollars"
    if whole == "0" and cents:
        return f"{minus}{cents} cent{'' if cents == 1 else 's'}"
    return f"{minus}{whole} {unit} and {cents} cent{'' if cents == 1 else 's'}" if cents else f"{minus}{whole} {unit}"


_DIRECTION = re.compile(r"\b(up|down|rose|rise|rises|fell|fall|falls|gained|gains|lost|loses|dropped|drops|"
                        r"drop|declined|slid|jumped|climbed|by|moved down|moved up|dipped|dip|sank|slipped|decline|gain)\s+$", re.IGNORECASE)


def normalize(text: str, before: str = "") -> str:
    """`before` is text already spoken, so "down " in an earlier chunk still counts."""
    def percent(m: re.Match) -> str:
        # A sign becomes "up"/"down" unless a word like "fell" already says the direction.
        said = _DIRECTION.search(before + m.string[: m.start()])
        word = "" if said or not m.group(1) or not float(m.group(2)) else ("up " if m.group(1) == "+" else "down ")
        value = f"{float(m.group(2)):.1f}".rstrip("0").rstrip(".")
        return f"{word}{value} percent"

    text = _DOLLARS.sub(_dollars, text)
    text = _PERCENT.sub(percent, text)
    return _TICKER.sub(lambda m: _SPOKEN_NAMES[m.group(1)], text)


def clean(text: str, before: str = "") -> str:
    text = _URL.sub("", our_letters(text))
    text = _MD.sub("", _TAG.sub("", text))
    text = _SPELLED.sub(lambda m: re.sub(r"[^A-Za-z]", "", m[0]) + ("." if m[0].endswith(".") and "." not in m[1] else ""), text.replace("\n", " "))
    text = _MONEY.sub(lambda m: f"{m[2]} {_OTHER_MONEY[m[1]]}", text)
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
        self._buf += our_letters(_INVISIBLE.sub("", _ODD_SPACES.sub(" ", chunk)))
        cut = max(self._buf.rfind(" "), self._buf.rfind("\n"))
        if cut < 0:
            return ""
        if (m := _OPEN_TAG.search(self._buf[: cut + 1])) is not None:       # a tag that isn't closed yet
            cut = m.start() - 1
            if cut < 0:
                return ""
        if (m := _HALF_AMOUNT.search(self._buf[: cut + 1]) or _SPELLING.search(self._buf[max(0, cut - 80): cut + 1])) is not None:
            cut = m.start() - 1 + (max(0, cut - 80) if m.re is _SPELLING else 0)
            if cut < 0:
                return ""
        ready, self._buf = self._buf[: cut + 1], self._buf[cut + 1:]
        return self._release(ready)

    def flush(self) -> str:
        out, self._buf = self._release(self._buf), ""
        return out
