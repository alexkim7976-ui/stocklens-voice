"""The call receipt (docs/design-practice-mistake-receipt.md, rules R1 to R9): what the server did on one call, as counts. Filled
from the call's own events, so the model has no say in it. In memory only, and gone with the call."""
from collections import Counter
from statistics import median

from app.behind import LOOKUPS

FIELDS = ("checked", "fixed", "promises", "lookups", "saved", "declined", "cut_in", "practices", "first_words_ms")


class Receipt:
    def __init__(self) -> None:
        self.n: Counter = Counter()
        self.first: list[int] = []

    def note(self, kind: str, d: dict) -> None:
        """One timeline event."""
        if kind == "numbers":
            self.n["checked"] += d["checked"]
            self.n["fixed"] += d["fixed"]
        elif kind == "promise":
            self.n["promises"] += 1
        elif kind == "confirmation" and not d.get("kept", True):
            pass                                               # a yes to a texted code: nothing of theirs was saved
        elif kind == "confirmation":
            self.n["saved" if d["status"] == "committed" else "declined" if d["status"] == "cancelled" else "other"] += 1
        elif kind in ("interrupt", "late_interrupt"):
            self.n["cut_in"] += 1
        elif kind == "practice":
            self.n["practices"] += 1
        elif kind == "lookup":
            self.n["lookups"] += sum(t in LOOKUPS for t in d.get("tools", ()))
        elif kind == "tool":
            self.n["lookups"] += d.get("name") in LOOKUPS
        elif kind == "first_words" and len(self.first) < 200:
            self.first.append(d["ms"])

    def counts(self) -> dict[str, int]:
        """What happened. What didn't is left out."""
        out = {k: self.n[k] for k in FIELDS if self.n[k]}
        if self.first:
            out["first_words_ms"] = round(median(self.first))
        return out


def _s(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


KEPT = "I keep no recording and no transcript of this call, only its time, its length and counts."


def kept(r: dict, yes_or_no: bool) -> str:
    """"Do you record this call?" "No." first. "What do you keep?" is no such question."""
    return ("No. " if yes_or_no else "") + KEPT + (f" You also saved {_s(r['saved'], 'change')}." if r.get("saved") else "")


def spoken(r: dict) -> str:
    parts = []
    if r.get("checked"):
        parts.append(f"I checked {_s(r['checked'], 'number')} against the data" + (f" and corrected {r['fixed']}." if r.get("fixed") else "."))
    if r.get("promises"):
        parts.append(f"I stopped {_s(r['promises'], 'answer')} that broke my rules.")
    saved, declined = r.get("saved", 0), r.get("declined", 0)
    parts.append((f"You saved {_s(saved, 'change')}" if saved else "Nothing was saved") + (f" and turned down {declined}." if declined else "."))
    parts.append(KEPT)
    return " ".join(parts)
