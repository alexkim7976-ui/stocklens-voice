"""Words the speech recognizer should expect at this moment of the call.

The call starts with one list (twiml.stt_hints). During the call Twilio takes a new one in a `hints` message, which it
applies between two things the caller says. So after "Should I save that?" the list starts with yes and no, and a stock
that is being talked about comes before the others. Every company stays in every list, because callers change the
subject. Only fixed words are used, never anything the caller said.
"""
import re

from app import fiction
from app.market.mock import NAMES, STOCKS

YES_NO = ("yes", "no", "yes please", "no thanks", "go ahead", "cancel")
NUMBERS = ("percent", "dollars", *(f"{n} percent" for n in (3, 5, 10)), "shares")
BACK = ("I'm back", "okay I'm back")
ABOUT = ("price alert", "percent", "headlines", "compare", "why did it move", "when did it start")
ALWAYS = ("S and P 500", "Nasdaq", "the market", "show me", "hold on", "say that again", "speak slower", "call my phone", "what can you do", "did you call me", "goodbye")

_NUMBER = re.compile(r"\b(?:what (?:percent|level|price)|which level|how (?:far|many|much))\b[^.!?]*\?", re.I)
_YES_NO = re.compile(r"(?:^|[.!?] )(?:want|should|shall|would you like|do you|can you|is that|ready)\b[^.!?]*\?(?: say yes[^?]*| press [^?]*)?$", re.I)


def asked(last: str) -> dict[str, bool]:
    """What kind of answer our last words asked for."""
    number = bool(_NUMBER.search(last or ""))
    return {"number": number, "yes_no": not number and bool(_YES_NO.search((last or "").strip()))}


def _company(symbol: str) -> str:
    return fiction.NAMES[symbol] if fiction.enabled() else NAMES[symbol]


def for_moment(recent: list[str] | tuple = (), yes_no: bool = False, number: bool = False, on_hold: bool = False) -> str:
    now = [_company(s) for s in recent if s in STOCKS]
    companies = [*now, *(_company(s) for s in STOCKS)]
    if fiction.enabled():
        companies += [name.split()[0] for name in companies]
    always = [w for w in ALWAYS if not (fiction.enabled() and w in ("S and P 500", "Nasdaq"))] + (["Big 500", "Tech 100"] if fiction.enabled() else [])
    first = BACK if on_hold else YES_NO if yes_no else NUMBERS if number else ()
    return ", ".join(dict.fromkeys([*first, *companies, *(ABOUT if not on_hold else ()), *always]))
