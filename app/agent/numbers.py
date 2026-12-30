"""Every price and percent the model says is checked before the caller hears it (docs/design-checked-numbers.md).

`Facts` is what this call knows: the numbers the tools returned, and today's market. `NumberGuard` sits between the speech
cleaner and the socket. Words go out as they come; only the words that lead up to a number wait for it. A number that doesn't
match is never sent: the right sentence comes instead, or, for a change that waits for a yes, the change is said in full.
"""
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

from app.agent.speech import clean
from app.fiction import from_fiction
from app.market.mock import BASE, NAMES, SECTOR, SECTOR_WORD, STOCKS, MockMarket

log = logging.getLogger("numbers")
MAX_FACTS = 600
MAX_HELD_WORDS = 12

# ---------------- numbers in text ----------------

_ONES = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
                                    "sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * i for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_BIG = {"hundred": 100, "thousand": 1000}
_NUMBER_WORDS = {*_ONES, *_TENS, *_BIG}
_W = "(?:" + "|".join(_NUMBER_WORDS) + ")"
_NUM = rf"(?:\d[\d,]*(?:\.\d+)?|(?:a )?{_W}(?:[ -](?:and )?(?:a )?(?:{_W}|point|half)\b)*|half an?)"
_UNIT = r"percent(?:age points?)?|per cent|pct|basis points?|points?|(?:us )?dollars?|usd|bucks?|cents?|euros?|eur|pounds?(?: sterling)?|yen|rupees?"
_MANY = {                                                      # moves said without a number, and how big the move would have to be
    r"doubled|tripled|quadrupled|\w+fold|(?:two|three|four|five|ten) times (?:its|the) (?:value|price)": 90,
    r"halved|half (?:of )?its value|by half|to half|(?:cut|sliced|chopped) in half": -45,
    r"(?:record|all[- ]time|lifetime|historic) (?:high|peak)|highest (?:price |level )?ever": 1000,
    r"(?:record|all[- ]time|lifetime|historic) low|lowest (?:price |level )?ever|(?:trading (?:in \w+ )?(?:was|is|has been) )?(?:halted|suspended)": -1000,
    r"by (?:(?:roughly|about|around|nearly|almost|over|more than|at least) )?(?:a|one|two|three) (?:third|quarter|fifth|tenth)s?|(?:a|one|two|three) (?:third|quarter|fifth|tenth)s? of (?:its|their) value": -9,
    r"(?:almost|nearly) (?:everything|all of it|all (?:of )?its value)|lost (?:everything|it all)": -80,
    r"to zero(?! ?%| percent| dollars| point)|bankrupt|worthless|wiped out|delisted": -95,
    r"triple digits": 100, r"double digits": 10,
    r"crashed|collapsed|plummeted|cratered|imploded|tanked": -5, r"skyrocketed|exploded|mooned": 5}
_MULTI = "|".join(_MANY)
_CLAIM = re.compile(
    rf"(?<![\w.,:$/])(?P<n>{_NUM})(?:(?: (?:whole|full|entire|solid|massive|huge|big|single|something|or so)(?= p))?(?P<scale> (?:million|billion|trillion))?(?: ?%|[ -]?(?P<unit>{_UNIT})\b)"
    rf"(?P<cents> and (?P<c>{_NUM}) cents?\b)?|(?P<bare>(?![\d/]|[.,:]\d|\w|-\w| ?%)))"
    rf"|(?P<multi>\b(?:{_MULTI})\b)|(?P<frac>(?<![\w/])\d+/\d+(?![\w/]))"
    rf"|(?<!\S)(?P<odd>[^\s%]{{0,20}}\d[^\s%]{{0,20}})(?: ?%| (?:{_UNIT})\b)", re.I)
_LONE_PERCENT = re.compile(r"\b(?:percent|per cent|pct)\b", re.I)
_BEFORE_PERCENT = set("a an what which how many much in the by of or and per few that your any this as some small big large tiny certain same higher lower "
                      "fixed set each one another different exact right half whole full daily weekly simulated total other bigger smaller say use pick choose".split())
_AT_A_PRICE = re.compile(r"\b(?:(?:is|now|currently|still|trading|sitting|priced|closed|opened|price is|stands) (?:now |currently )?(?:at|around|about|near)|usd|"
                         r"price (?:today |now )?is(?: now)?|(?:costs?|costing|worth|goes for|trades for|sells for)(?: about| around)?|(?:is|was|'s|are|now|currently) (?:up|down|minus|plus|negative|off)(?: by| about| around)?|fell|rose|gained|lost|dropped|plunged|tumbled|sank|jumped|climbed|surged|slid|shed|(?:is|'s|was) (?:up|down) (?:like|some|maybe|roughly|nearly|almost|over|by like)|'s at) $", re.I)
_NOT_A_PRICE = re.compile(r"\s*(?:a\.?m|p\.?m|o'clock|times?|days?|weeks?|months?|minutes?|hours?|sessions?|shares?|stocks?|alerts?|places?|points?|straight|of|out|or|to|and|in|consecutive|times|st|nd|rd|th)\b", re.I)
_AT_THE_END = re.compile(r"[.!?](?=\s|$)")


def value_of(words: str) -> tuple[float, int] | None:
    """"6.2" -> (6.2, 1 decimal); "twenty two point five" -> (22.5, 1)."""
    t = words.lower().replace(",", "").strip()
    if t[:1].isdigit():
        try:
            return float(t), len(t.partition(".")[2])
        except ValueError:
            return None
    if t in ("half a", "half an"):
        return 0.5, 1
    total = part = 0.0
    parts = re.split(r"[ -]", t)
    for i, w in enumerate(parts):
        if w == "point":
            digits = "".join(str(_ONES[x]) for x in parts[i + 1:] if x in _ONES and _ONES[x] < 10)
            return (float(f"{int(total + part)}.{digits}"), len(digits)) if digits else None
        if w == "half":
            return total + part + 0.5, 1
        if w in _ONES or w in _TENS:
            part += _ONES.get(w, 0) + _TENS.get(w, 0)
        elif w == "hundred":
            part = (part or 1) * 100
        elif w == "thousand":
            total, part = total + (part or 1) * 1000, 0.0
    return total + part, 0


@dataclass(frozen=True)
class Claim:
    start: int
    end: int
    kind: str                # "pct", "usd", "bare" (131.80 without a unit) or "multi" (doubled)
    value: float
    decimals: int


def claim_in(text: str, pos: int = 0, before: str = "") -> Claim | None:
    """The next money amount, percent or bare decimal."""
    while (m := _CLAIM.search(text, pos)) is not None:
        if m["multi"]:
            return Claim(m.start(), m.end(), "multi", float(next(v for k, v in _MANY.items() if re.match(k, m["multi"], re.I))), 0)
        if m["frac"]:
            if _AT_A_PRICE.search((before + text[:m.start()])[-40:]):
                return Claim(m.start(), m.end(), "bare", float("nan"), 0)
            pos = m.end()
            continue
        if m["odd"]:                                           # "1e2 percent": not a number anybody can check
            return Claim(m.start(), m.end(), "pct", float("nan"), 0)
        got = value_of(m["n"])
        if got is None or m["bare"] is not None and "." not in m["n"] and not (
                _AT_A_PRICE.search((before + text[:m.start()])[-40:]) and not _NOT_A_PRICE.match(text[m.end():])):
            pos = max(m.end(), m.start() + 1)
            continue
        value, decimals = got
        unit = (m["unit"] or "").lower().removeprefix("us ")
        kind = "bare" if m["bare"] is not None else "usd" if unit.startswith(("dollar", "cent", "usd", "buck")) else "pct"
        if unit.startswith(("eur", "pound", "yen", "rupee")):
            kind, value = "usd", -value                        # all prices here are in dollars, so no other money can be right
        if unit.startswith("basis"):
            value, decimals = value / 100, 2
        if unit.startswith("cent"):
            value, decimals = value / 100, 2
        end = m.end()
        if m["cents"]:
            if kind == "usd" and unit.startswith("dollar") and (c := value_of(m["c"])) is not None:
                value, decimals = value + c[0] / 100, 2
            else:
                end = m.start("cents")
        if m["scale"]:
            value *= {"m": 1e6, "b": 1e9, "t": 1e12}[m["scale"].strip()[0].lower()]
        return Claim(m.start(), end, kind, value, decimals)
    return None


# ---------------- the words around a number ----------------

_UP_NOW = set("up rose risen gained climbed jumped higher rising gaining climbing jumping rallied surged soared advanced".split())
_DOWN_NOW = set("down fell fallen dropped lost lower falling dropping losing declined declining slid slipped sank sinking plunged "
                "tumbled".split())
_UP_IF = set("rises rise gains gain climbs climb jumps jump increases increase above".split())
_DOWN_IF = set("falls fall drops drop loses lose declines decline decreases decrease below".split())
_LEAD = (_UP_NOW | _DOWN_NOW | _UP_IF | _DOWN_IF | set(
    "is was are were be been has have had at to by of from about around roughly nearly almost over under just only a an trading sitting "
    "currently now still also moved moving moves move more than less least approximately past close another some today it's that's isn't "
    "wasn't not price priced costs cost costing minus plus negative worth leading trailing lagging flat change changed changes increased decreased would returns usd "
    "cut sliced chopped record all-time lifetime historic highest lowest like hit hits reached got".split()))
_NOT = re.compile(r"\b(?:not|never|isn't|wasn't|aren't|didn't|hasn't|haven't|doesn't)\b", re.I)
_ALERTISH = re.compile(r"\b(?:alerts?|at least|or more|usual\w*|typical\w*|levels?|would(?! you like)|could|thresholds?|simulated move|remind\w*)\b", re.I)
_LEVELISH = re.compile(r"\b(?:alerts?|if|when|whenever|once|levels?|drops?|falls?|rises?|set|save|make|change|instead|reach\w*|hits?|hitting|targets?|days?|sessions|moves?|shares?)\b", re.I)
_THEIR_ALERTS = re.compile(r"\byou(?:'ve| (?:\w+ )?have)\b.*\balerts?\b|\byour\b.*\balerts? (?:is|are|goes|go|was|were)\b", re.I)
_SUGGESTION = re.compile(r"\b(?:would you like|for example|example|such as|like this|(?:which|what) (?:alert )?level|you (?:can|could) say)\b", re.I)
_ASSUMED = re.compile(r"\b(?:if|when|whenever|once)\b", re.I)
_PAST = re.compile(r"\b(?:weeks?|weekly|sessions?|best|worst|yesterday|(?:mon|tues|wednes|thurs|fri)day|last (?:few |five |two |three )?days|days|"
                   r"january|february|march|april|june|july|august|september|october|november|december|closed|earlier|previous(?:ly)?|prior|last close|started the day)\b", re.I)
_VERSUS = re.compile(r"\b(?:than|against|versus|vs|relative|compared|ahead|behind|beat\w*|outperform\w*|underperform\w*|trail\w*|gap|"
                     r"difference|stronger|weaker|worse|better|away)\b", re.I)
_PRETEND = re.compile(r"\b(?:if|with|after|suppose|would|then)\b|'d\b", re.I)      # what a "what if" talks about
_IN_GENERAL = re.compile(r"\b(?:is|are|isn't|would be|counts as|happens?)\b.*\b(?:rare\w*|unusual|uncommon|common|big|bigger|large|larger|small|smaller|normal|"
                         r"often|most days|a lot|quite|typical)\b", re.I)                # "a 3 percent drop is rare": no claim about today
_NOW = re.compile(r"\b(?:is|was|trading|sits?|stands?|today)\b|'s\b", re.I)
_FROM_LEVEL = re.compile(r"\b(?:beyond|past|away from|short of|to go)\b", re.I)
_OR_MORE = re.compile(r"^\W*or (?:more|less|higher|lower|above|below)\b", re.I)
_COMPARED = re.compile(r"\b(?:more|less) than\s*$", re.I)     # "more than 5 percent" compares with a number, not with the market
_SMALLER = re.compile(r"\b(?:less|smaller|better|worse)\b", re.I)
_THEIR_MONEY = re.compile(r"\b(?:your|you'd|holdings?|portfolio|shares?|total|value)\b", re.I)
_PRICE = re.compile(r"\b(?:at|price|priced|costs?|trading|worth|is|to|around|about)\b", re.I)
_ABOUT = {"about", "around", "roughly", "approximately", "some"}
_MORE = re.compile(r"\b(?:more than|over|at least|past)(?: \w+)?\s*$", re.I)
_LESS = re.compile(r"\b(?:less than|under|below)(?: \w+)?\s*$", re.I)
_NEARLY = re.compile(r"\b(?:nearly|almost|close to|just under)(?: \w+)?\s*$", re.I)

_WHO = {NAMES[s].lower(): s for s in STOCKS} | {s.lower(): s for s in (*STOCKS, "SPY", "QQQ")} | {
    "google": "GOOGL", "facebook": "META", "jp morgan": "JPM", "j.p. morgan": "JPM", "s and p 500": "SPY", "s&p 500": "SPY", "s and p": "SPY",
    "s&p": "SPY", "the market": "SPY", "broader market": "SPY", "overall market": "SPY", "whole market": "SPY", "nasdaq 100": "QQQ",
    "nasdaq": "QQQ", "technology": "XLK", "tech": "XLK", "consumer discretionary": "XLY", "consumer": "XLY", "communication services": "XLC",
    "communications": "XLC", "communication": "XLC", "financials": "XLF", "financial": "XLF", "banks": "XLF", "bank": "XLF",
    "its sector": "*", "the sector": "*", "similar companies": "*", "sector": "*"}
_WHO_RE = re.compile(r"(?<![\w&])(" + "|".join(re.escape(k) for k in sorted(_WHO, key=len, reverse=True)) + r")(?![\w&])", re.I)


def _named(text: str) -> list[str]:
    return list(dict.fromkeys(_WHO[m[1].lower()] for m in _WHO_RE.finditer(from_fiction(text))))


def _sentence(text: str) -> str:
    ends = [m.end() for m in _AT_THE_END.finditer(text)]
    return text[ends[-1]:] if ends else text


def _way(words: str) -> tuple[int, bool]:
    """The direction said just before a number (+1, -1 or 0), and whether it states a fact ("fell") or not ("falls")."""
    for w in reversed(re.findall(r"[a-z']+", words.lower())[-6:]):
        if w in _UP_NOW or w in _DOWN_NOW:
            return (1 if w in _UP_NOW else -1), True
        if w in _UP_IF or w in _DOWN_IF:
            return (1 if w in _UP_IF else -1), False
    return 0, False


def _fits(claim: Claim, before: str, v: float, words: bool = True) -> bool:
    """Is `claim` a fair way to say v? Rounded, "about", "more than", "nearly"."""
    n, eps = claim.value, 1e-6
    unit = 10 ** -claim.decimals
    if words and _MORE.search(before):
        return v >= n - eps
    if words and _LESS.search(before):
        return 0 <= v <= n + eps
    if words and _NEARLY.search(before):
        return 0 <= n - v < unit + eps
    if set(re.findall(r"[a-z]+", before.lower())[-2:]) & _ABOUT:
        return abs(v - n) < unit + eps
    if claim.kind == "usd" and claim.decimals == 0:
        return abs(v - n) < 1                                  # "131 dollars" for 131.80
    return abs(v - n) <= unit / 2 + eps


# ---------------- what this call knows ----------------

@dataclass(frozen=True)
class Fact:
    kind: str
    value: float
    who: str | None = None
    signed: bool = False
    level: bool = False      # an alert's level, a typical move, a what-if: no fact about today
    past: bool = False       # another day, or the week
    versus: bool = False     # a gap to something else
    assumed: bool = False    # the pretend move of a "what if"
    turn: int | None = None  # None: said by the server itself, or true for the whole call


@dataclass(frozen=True)
class Proposal:
    turn: int
    kind: str
    payload: dict
    summary: str


_LEVEL_KEYS = ("threshold", "target", "typical", "largest", "assumed", "days_at_least", "asked")


class Facts:
    def __init__(self, scenario: Callable[[], dict], market: MockMarket | None = None):
        self.scenario, self.market = scenario, market or MockMarket()
        self.items: list[Fact] = []
        self.said: list[tuple[float, int]] = []                # numbers the caller said
        self.last_words = ""
        self.proposal: Proposal | None = None

    def caller(self, text: str) -> None:
        self.last_words = text
        for m in re.finditer(rf"(?<![\w.]){_NUM}", text or "", re.I):
            if (got := value_of(m[0].rstrip(","))) is not None:
                self.said.append(got)
        self.said = self.said[-60:]

    def propose(self, turn: int, kind: str, payload: dict, summary: str) -> None:
        self.proposal = Proposal(turn, kind, payload, summary)

    def saw(self, turn: int, name: str, args: dict, result: dict) -> None:
        """A tool's result."""
        if result.get("status") or "error" in result and "current_price_usd" not in result:
            return
        who = args.get("symbol")
        who = _WHO.get(str(who).lower(), None) if who else None
        self._walk(result, turn, who, (), untrusted=name == "get_news")

    def heard(self, text: str) -> None:
        """The server's own words are built from data."""
        self.items += self._in_words(clean(text), None, None)
        del self.items[:-MAX_FACTS]

    def alert(self, a: dict) -> None:
        """What an alert call is about."""
        self._walk(a, None, a.get("symbol"), ())

    def _walk(self, x, turn, who, path, untrusted=False) -> None:
        if isinstance(x, dict):
            here = x.get("symbol") if x.get("symbol") in BASE else None
            who = here or who
            for k, v in x.items():
                key = str(k).lower()
                inner = {"spy": "SPY", "qqq": "QQQ"}.get(key, who)
                if key.endswith("%") and (n := value_of(key[:-1])):
                    self._keep(Fact("pct", n[0], who, level=True, turn=turn))
                if isinstance(v, bool) or v is None:
                    continue
                if isinstance(v, (int, float)):
                    self._number(key, float(v), turn, x, who, path)
                elif isinstance(v, str):
                    if key not in ("note", "instruction", "message", "as_of", "source"):
                        self.items += [Fact(f.kind, f.value, f.who or who, f.signed, f.level or untrusted or who is None, f.past, f.versus, turn)
                                       for f in self._in_words(clean(v), who, turn)]
                else:
                    self._walk(v, turn, inner, (*path, key), untrusted)
        elif isinstance(x, list):
            for v in x:
                self._walk(v, turn, who, path, untrusted)
        del self.items[:-MAX_FACTS]

    def _number(self, key: str, v: float, turn, d: dict, who, path) -> None:
        kind = "pct" if "pct" in key else "usd" if "usd" in key or key in ("price", "close", "target_price") else None
        if kind is None:
            return
        if key.startswith(("spy_", "qqq_", "market_")):
            who = "QQQ" if key.startswith("qqq_") else "SPY"
        elif key.startswith("sector_"):
            who = d.get("sector_etf", who)
        versus = key.startswith(("relative", "difference"))
        level = any(k in key or any(k in p for p in path) for k in _LEVEL_KEYS)
        past = key in ("week_change_pct", "close") or any(p in ("days", "best_day", "worst_day") for p in path)
        self._keep(Fact(kind, v, who, signed="change" in key and not versus and not level and kind == "pct", level=level, past=past,
                        versus=versus, assumed="assumed" in key, turn=turn))

    def _keep(self, f: Fact) -> None:
        self.items.append(f)

    def _in_words(self, text: str, who, turn) -> list[Fact]:
        out, pos, mark = [], 0, 0
        while (c := claim_in(text, pos)) is not None:
            before = text[:c.start]
            sent = _sentence(before)
            names = _named(text[mark:c.start]) or _named(sent)
            way, now = _way(before[mark:])
            level = bool(_ALERTISH.search(sent)) or (not now if c.kind == "pct" else bool(_ASSUMED.search(sent) or way and not now))
            out.append(Fact(c.kind if c.kind != "bare" else "usd", (way or 1) * c.value if c.kind == "pct" else c.value,
                            names[-1] if names else who, signed=bool(way) and c.kind == "pct", level=level, turn=turn))
            pos = mark = c.end
        return out

    def today(self, symbol: str) -> list[Fact]:
        """What is true of this stock, index or sector right now, asked or not."""
        if symbol not in BASE:
            return []
        s = self.scenario()
        c = self.market.market_context(symbol, s)
        q = self.market.quote(symbol, s)
        out = [Fact("pct", q.change_pct, symbol, signed=True), Fact("usd", q.price, symbol),
               Fact("usd", abs(q.price - q.price / (1 + q.change_pct / 100)) if q.change_pct > -100 else q.price, symbol),
               Fact("pct", c["relative_to_spy_pct"], symbol, versus=True), Fact("pct", q.change_pct - c["qqq_change_pct"], symbol, versus=True)]
        if q.change_pct > -100:
            out.append(Fact("usd", q.price / (1 + q.change_pct / 100), symbol, past=True))          # "from its previous close of"
        if "relative_to_sector_pct" in c:
            out.append(Fact("pct", c["relative_to_sector_pct"], symbol, versus=True))
        return out


def truth(facts: Facts, symbol: str, past: bool = False) -> str:
    """The right sentence about it."""
    name = {"SPY": "the S and P 500", "QQQ": "the Nasdaq 100"}.get(symbol) or (f"the {SECTOR_WORD[symbol]} sector" if symbol in SECTOR_WORD
                                                                               else NAMES[symbol])
    if past and symbol in STOCKS:
        w = facts.market.week(symbol, facts.scenario())["week_change_pct"]
        return f"Over the last five sessions, {name} is " + ("unchanged." if abs(w) < 0.05 else f"{'up' if w > 0 else 'down'} {abs(w):.1f}%.")
    q = facts.market.quote(symbol, facts.scenario())
    way = "unchanged" if abs(q.change_pct) < 0.05 else f"{'up' if q.change_pct > 0 else 'down'} {abs(q.change_pct):.1f}%"
    return f"{name[0].upper()}{name[1:]} is {way} today" + ("." if symbol in SECTOR_WORD else f", at ${q.price:.2f}.")


# ---------------- the verdict on one number ----------------

OK, WRONG, MISREAD, LATER = "ok", "wrong", "misread", "later"


def _verdict(f: Facts, turn: int, claim: Claim, before: str, mark: int, after: str, end: str, who: list[str]) -> str:
    """`before`: everything said until this number. `mark`: where the last number ended. `after`: the rest of the sentence so far.
    `end`: how the sentence ended, if it did. `who`: the stocks this number may be about."""
    sent, ended = _sentence(before), bool(end)
    since = before[max(mark, len(before) - len(sent)):]
    clause = re.split(r"[,;:]|\b(?:but|only)\b", since)[-1]
    way, now = _way(since)
    if (claim.kind == "pct" and claim.value == 100 and not way) or _NOT.search(" ".join(clause.split()[-6:])):
        return OK
    if claim.kind == "multi":
        if not who or not (_named(sent) or re.search(r"\b(?:it|it's|its|they|shares)\b", sent, re.I)) or _ALERTISH.search(sent) or _ASSUMED.search(clause) or end == "?":
            return OK
        moved = f.market.quote(who[-1], f.scenario()).change_pct
        return OK if (abs(moved) >= claim.value if claim.value in (10, 100) else moved >= claim.value if claim.value > 0 else moved <= claim.value) else WRONG
    kinds = ("pct", "usd") if claim.kind == "bare" else (claim.kind,)
    fresh = [x for s in who for x in f.today(s)]
    about = [x for x in (*fresh, *f.items) if x.kind in kinds]
    rest = sent + " " + after

    def strict() -> str:
        waiting = False
        for x in about:
            if x.level or not (x.who in who or (x.who is None and x.versus)) or x.turn not in (None, turn, turn - 1) and not x.past:
                continue
            v = x.value * way if way and (x.signed or x.versus and x.who and not _SMALLER.search(rest)) else abs(x.value)
            if abs(x.value) < 0.05 and x.kind == "pct":
                v = 0.0
            if not _fits(claim, since, v):
                continue
            if x.past and not _PAST.search(f"{rest} {before} {f.last_words}") or x.versus and not _VERSUS.search(f"{_COMPARED.sub('', sent)} {after}"):
                waiting = True
                continue
            return OK
        return LATER if waiting and not ended else WRONG

    def loose(level_only: bool = False) -> bool:
        return any(_fits(claim, since, abs(x.value), words=False) for x in about if x.level or not level_only)

    if claim.kind == "bare" and not way and not _PRICE.search(" ".join(since.split()[-2:])) and not re.search(r"\b(?:minus|plus|negative|off)\s*$", since, re.I):
        return OK
    factual = bool(who and claim.kind != "usd" and way and now and not _ALERTISH.search(sent) and not _ASSUMED.search(clause))
    priced = bool(who and claim.kind != "pct" and not way and not _ALERTISH.search(sent) and not _THEIR_MONEY.search(sent)
                  and _PRICE.search(" ".join(since.split()[-3:])) and not _ASSUMED.search(clause))
    state = strict() if factual or priced else None
    if state in (OK, LATER):
        return state
    mine = any(_fits(claim, since, v, words=False) for v, _ in f.said)       # the caller said this number
    if factual and "today" not in rest.lower() and _PRETEND.search(rest) and any(
            x.assumed and x.turn in (turn, turn - 1) and _fits(claim, since, abs(x.value)) and way * x.value > 0 for x in about):
        return OK                                              # "with Nvidia down 10 percent, you'd have ..."
    if priced and mine and not _NOW.search(sent):              # "Nvidia at 150 dollars or more?"
        if not ended:
            return LATER
        if end == "?" or _OR_MORE.search(after):
            return OK
    p = f.proposal if f.proposal is not None and f.proposal.turn == turn else None
    if p is not None and (n := _asked_for(p.payload)):
        if claim.kind in n and _fits(claim, since, n[claim.kind], words=False):
            return OK if _same_change(p.payload, way, sent) else MISREAD
        if state is None:
            old = p.kind == "update_alert" and any(x.level and x.who == p.payload.get("symbol") and _fits(claim, since, abs(x.value)) for x in about)
            if old or any(not x.level and _fits(claim, since, abs(x.value)) for x in (*about, *f.today(p.payload.get("symbol", "")))
                          if x.kind in kinds):
                return OK
            return MISREAD
    if state is not None:
        return state
    if _THEIR_ALERTS.search(sent):
        return OK if loose(level_only=True) else WRONG
    if _SUGGESTION.search(sent):
        return OK
    if loose():
        return OK
    if mine and _LEVELISH.search(sent):
        return OK
    assumed = [x for x in f.items if x.level and x.turn == turn and x.value and x.kind == "pct"]
    if _ASSUMED.search(clause) and not (assumed and claim.kind == "pct"):
        return OK                                              # "if it goes above 150 dollars": nobody's data
    if claim.kind == "pct" and _FROM_LEVEL.search(rest) and any(
            _fits(claim, since, abs(abs(m.value) - x.value)) for m in fresh if m.signed for x in about if x.level and x.who == m.who):
        return OK                                              # "1.2 points beyond your alert"
    if claim.kind == "pct" and not now and "today" not in rest.lower():
        if not ended:
            return LATER
        if _IN_GENERAL.search(after):
            return OK
    if claim.kind == "pct" and not way and not _named(sent):    # "Would 5 percent work, or 8 percent?"
        return LATER if not ended else OK if end == "?" else WRONG
    return WRONG


def _asked_for(payload: dict) -> dict[str, float]:
    """The numbers of a change that waits for a yes, by kind."""
    pct = payload.get("threshold_pct", payload.get("change_pct"))
    out = {"pct": abs(pct)} if pct is not None else {}
    if payload.get("target_price") is not None:
        out["usd"] = payload["target_price"]
    return out


def _same_change(payload: dict, way: int, sent: str) -> bool:
    """The number is right. Is it the right stock and direction too?"""
    said = [s for s in _named(sent) if s in STOCKS]
    if said and payload.get("symbol") and payload["symbol"] not in said:
        return False
    wanted = payload.get("direction") or ("down" if payload.get("change_pct", 1) < 0 else "up")
    return not way or wanted == "either" or way == (1 if wanted == "up" else -1)


_SHARES = re.compile(rf"(?<![\w.])({_NUM}) (?:\w+ )?shares?\b", re.I)
_AT_HOUR = re.compile(rf"\bat ({_NUM})\b(?! ?(?:percent|dollars))", re.I)
_HOURS = re.compile(rf"(?<![\w.])({_NUM}) hours?\b", re.I)


def _misread_at_the_end(p: Proposal, said: str) -> bool:
    """Shares, an hour, a number of hours: said, but not the ones that would be saved."""
    def other(pattern: re.Pattern, n: float) -> bool:
        got = [v[0] for m in pattern.finditer(said) if (v := value_of(m[1])) is not None]
        return bool(got) and all(abs(g - n) > 1e-6 for g in got)
    if p.payload.get("shares") is not None:
        return other(_SHARES, float(p.payload["shares"]))
    label = p.payload.get("label") or ""
    if m := re.search(r"\bat (\d+) [AP]M", label):
        return other(_AT_HOUR, float(m[1]))
    if m := re.search(r"\bfor (\d+(?:\.\d+)?) hour", label):
        return other(_HOURS, float(m[1]))
    return False


# ---------------- in the stream ----------------

NO_NUMBER = "Sorry, I can't back that number up with my data, so I won't say it."


class NumberGuard:
    """One reply. Feed it cleaned words; it gives back what may be said now."""

    def __init__(self, facts: Facts, turn: int, recent: list[str]):
        self.facts, self.turn, self.recent = facts, turn, recent[:2]
        self.buf, self.said, self.mark = "", "", 0
        self.about: list[str] = []                             # who the last number was about
        self.checked = self.fixed = 0
        self.stopped = self.misread = self.broken = False      # stopped: the rest of the model's answer is not wanted

    def feed(self, text: str) -> str:
        if self.stopped:
            return ""
        self.buf += text
        return self._safely(final=False)

    def flush(self) -> str:
        if self.stopped:
            return ""
        out = self._safely(final=True)
        p = self.facts.proposal
        if not self.stopped and not self.broken and p is not None and p.turn == self.turn and _misread_at_the_end(p, self.said):
            self.misread = self.stopped = True
            self.fixed += 1
        return out

    def _safely(self, final: bool) -> str:
        if not self.broken:
            before = self.said
            try:
                return self._run(final)
            except Exception as e:  # noqa: BLE001 - a bug here is no reason to end the call
                log.warning("number check failed err=%s", type(e).__name__)
                self.broken = True
                gone = self.said[len(before):]                 # released in this round, but never handed over
                out, self.buf = gone + self.buf, ""
                self.said = before + out
                return out
        out, self.buf = self.buf, ""
        self.said += out
        return out

    def _release(self, n: int) -> str:
        out, self.buf = self.buf[:n], self.buf[n:]
        self.said += out
        return out

    def _run(self, final: bool) -> str:
        out = ""
        while (c := self._next_claim()) is not None:
            rest = self.buf[c.end:]
            start = self._lead(c.start)
            if not final and not self._complete(c, rest):
                return out + self._release(start)
            end = _AT_THE_END.search(rest)
            before = self.said + self.buf[:c.start]
            who = self._who(before)
            v = _verdict(self.facts, self.turn, c, before, self.mark, rest[:end.start()] if end else rest, end[0] if end else "." if final else "", who)
            if v == LATER:
                return out + self._release(start)
            self.checked += 1
            if v == OK:
                out += self._release(c.end)
                self.mark, self.about = len(self.said), who
                continue
            lead = self.buf[start:c.start]
            out += self._release(start)
            self.buf, self.stopped, self.misread = "", True, v == MISREAD
            self.fixed += 1
            if not self.misread:
                extra = self._instead(c, lead, who)
                self.said += extra
                out += extra
            return out
        return out + self._release(len(self.buf) if final else self._held())

    def _next_claim(self) -> Claim | None:
        c = claim_in(self.buf, before=self.said)
        m = _LONE_PERCENT.search(self.buf[:c.start] if c else self.buf)
        if m is not None:                                      # "down XCIX percent": a percent of what?
            before = (self.said + self.buf[:m.start()]).split()
            if before and before[-1].lower() not in _BEFORE_PERCENT and before[-1][-1].isalnum() and value_of_word(before[-1]) is None:
                return Claim(m.start(), m.end(), "pct", float("nan"), 0)
        return c

    @staticmethod
    def _complete(c: Claim, rest: str) -> bool:
        """Could the next words still belong to it? "131 dollars" may go on "and 80 cents"."""
        if not rest.strip():
            return False
        if c.kind in ("pct", "multi"):
            return True
        m = re.match(r"\s*(\S+)(\s+(\S+)(\s+\S+)?)?", rest)
        if c.kind == "bare":
            return m[1].lower() not in ("million", "billion", "trillion", "percentage", "per", "basis", "us") or m[3] is not None
        return m[1].lower() != "and" or (m[3] is not None and (value_of_word(m[3]) is None or m[4] is not None))

    def _tokens(self, upto: int) -> list[re.Match]:
        return list(re.finditer(r"\S+\s*", self.buf[:upto]))

    def _lead(self, upto: int) -> int:
        """Where the words that lead up to a number begin: "is down about" 6.2 percent."""
        at = upto
        for t in reversed(self._tokens(upto)[-MAX_HELD_WORDS:]):
            if t[0].strip().lower() not in _LEAD:
                break
            at = t.start()
        return at

    def _held(self) -> int:
        """The buffer's end may be the beginning of a number, or lead up to one: that much waits."""
        tokens = self._tokens(len(self.buf))
        i = len(tokens)
        while i > 0 and len(tokens) - i < MAX_HELD_WORDS:
            w = tokens[i - 1][0].strip().lower()
            inside = w in ("and", "point", "half", "dollars", "dollar", "percentage", "per", "basis", "us", "million", "billion", "trillion")
            if not (w in _LEAD or w == "half" or value_of_word(w) is not None or re.fullmatch(r"[^a-z]*\d.*[^.,;:!?]", w) or (
                    w in ("of", "its", "their", "value") and i >= 2 and re.match(r"half|of|its|their|third|quarter|fifth|tenth", tokens[i - 2][0].lower())) or (
                    re.fullmatch(r"(?:third|quarter|fifth|tenth)s?|times", w) and i >= 2 and value_of_word(tokens[i - 2][0].strip()) is not None
                    or re.fullmatch(r"third|quarter|fifth|tenth", w) and i >= 2 and tokens[i - 2][0].strip().lower() == "a") or w in ("double", "triple", "wiped") or w == "in" and i >= 2 and tokens[i - 2][0].strip().lower() in ("cut", "sliced", "chopped") or inside and i >= 2 and (
                    value_of_word(tokens[i - 2][0].strip()) is not None or tokens[i - 2][0].strip().lower() in ("dollars", "dollar", "point"))):
                break
            i -= 1
        return tokens[i].start() if i < len(tokens) else len(self.buf)

    def _who(self, before: str) -> list[str]:
        """Named since the last number, else what that number was about, else the sentence before, else the last topic."""
        sent = _sentence(before)
        start = len(before) - len(sent)
        names = _named(before[max(self.mark, start):])
        if not names and self.mark > start:
            names = self.about
        if not names and _THEIR_MONEY.search(sent):
            return []
        names = names or self.about or [s for s in _named(before)[-2:]] or list(self.recent)
        if "*" in names:
            of = [s for s in (*_named(before), *self.recent) if s in SECTOR]
            names = [s for s in names if s != "*"] + list(dict.fromkeys(SECTOR[s] for s in of))
        return [s for s in dict.fromkeys(names) if s in BASE]

    def joint(self) -> str:
        """What goes between words that broke off and the sentence that replaces them."""
        done, space = not self.said.strip() or bool(re.search(r"[.!?]\s*$", self.said)), self.said[-1:] in ("", " ")
        return ("" if space else " ") if done else "- " if space else ". "

    def _instead(self, c: Claim, lead: str, who: list[str]) -> str:
        """The right words, joined to what was already said."""
        f, sent = self.facts, _sentence(self.said)
        past = bool(_PAST.search(f"{sent} {f.last_words}"))
        one = who[0] if len(who) == 1 else None
        way, now = _way(lead)
        if one is not None and not past and not _ALERTISH.search(sent) and not _THEIR_MONEY.search(sent) and not _SUGGESTION.search(sent):
            q = f.market.quote(one, f.scenario())
            up = q.change_pct > 0
            words = lead.split()
            if c.kind == "pct" and way and now and abs(q.change_pct) < 0.05 and words[0].lower() in ("is", "was", "it's"):
                return clean(f"{words[0]} unchanged today" + ("." if one in SECTOR_WORD else f", at ${q.price:.2f}."))
            if c.kind == "pct" and way and now and abs(q.change_pct) >= 0.05:
                i = max(i for i, w in enumerate(words) if w.lower() in _UP_NOW | _DOWN_NOW)
                w = words[i].lower()
                words[i:] = [("up" if up else "down") if w in ("up", "down") else ("higher" if up else "lower") if w in ("higher", "lower")
                             else ("rising" if up else "falling") if w.endswith("ing") else ("rose" if up else "fell")]
                return clean(" ".join(words)) + clean(f" {abs(q.change_pct):.1f}% today" + ("." if one in SECTOR_WORD else f", at ${q.price:.2f}."))
            if c.kind != "pct" and not way and lead and re.search(r"\b(?:at|is|trading|price|priced|costs)\s*$", lead, re.I):
                move = "unchanged" if abs(q.change_pct) < 0.05 else f"{'up' if up else 'down'} {abs(q.change_pct):.1f}%"
                return lead + clean(f"${q.price:.2f}, {move} today.")
        known = [] if _THEIR_MONEY.search(sent) and not who else who[:2]
        return self.joint() + clean(" ".join([NO_NUMBER, *(truth(f, s, past and s in STOCKS) for s in known)]))


def value_of_word(w: str) -> float | None:
    w = w.lower().rstrip(",")
    if re.fullmatch(r"\d[\d,]*(?:\.\d+)?", w):
        return float(w.replace(",", ""))
    if all(p in _NUMBER_WORDS for p in w.split("-")):
        return 1.0
    return None
