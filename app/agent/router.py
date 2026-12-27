"""Pre-fetch: run the obvious read-only tools before asking the model.

Without this, a question like "How is Nvidia doing?" costs two model round trips:
one where the model decides to call get_quote, and one to answer. A cheap keyword
check spots the stocks and topics in the caller's words, runs those read-only tools
in parallel, and hands the results to the model with the question, so it can answer
in one round trip.

Only read-only tools are pre-fetched. Anything that writes (alerts) still goes
through the model's propose -> caller confirms -> server commits flow.
"""
import asyncio
import json
import re

from app.agent.glossary import asked_term
from app.agent.tools import ToolContext, _NAME_TO_SYMBOL, run_tool
from app.market.mock import BASE, STOCKS

MAX_SYMBOLS = 2
_WORD = re.compile(r"[a-z0-9&$']+")
_ALERT_WORDS = {"alert", "alerts", "notify"}
_WATCH_WORDS = {"watchlist", "watching", "watch"}
_WHY_WORDS = {"why", "news", "happened", "happening", "headline", "headlines", "reason"}
_MARKET_WORDS = {"market", "markets", "s&p", "nasdaq", "compare", "compared", "sector", "why"}


_COMPARE_WORDS = {"compare", "compared", "comparing", "versus", "vs", "against", "better", "stronger", "weaker",
                  "worse"}
_WEEK_WORDS = {"week", "weekly", "week's"}
_FEW_DAYS = re.compile(r"\b(five|5|few|last) (trading )?days\b")
_EARNINGS_WORDS = {"earnings", "report", "reports", "reporting"}
_HISTORY_WORDS = {"fired", "triggered", "history"}
_PORTFOLIO_WORDS = {"portfolio", "holdings", "holding", "positions", "position", "shares", "profit", "pnl", "p&l",
                    "loss", "losses"}


# "How much does it usually move?", "Is 5 percent a lot?", "What level should I pick?"
_USUAL = re.compile(r"\b(usually|typical|typically|normally|how often|what level|which level|what percent(?:age)? should"
                    r"|percent a lot|a big move)\b")
_PERCENT = re.compile(r"(\d+(?:\.\d+)?) ?(?:percent|%)")


def find_symbols(text: str) -> list[str]:
    """Stocks mentioned by ticker ("NVDA", "$aapl") or name ("Nvidia"), in the order spoken."""
    low = text.lower()
    hits: dict[str, int] = {}
    for m in _WORD.finditer(low):
        sym = m.group().lstrip("$").upper()
        if sym in STOCKS:
            hits.setdefault(sym, m.start())
    for name, sym in _NAME_TO_SYMBOL.items():
        m = re.search(rf"\b{re.escape(name)}\b", low)
        if sym in STOCKS and m:
            hits[sym] = min(hits.get(sym, m.start()), m.start())
    return [s for s in sorted(hits, key=hits.get) if s in BASE][:MAX_SYMBOLS]


_TOPIC_WORDS = _MARKET_WORDS | _WHY_WORDS | {"price"}
_FOLLOW_UP = {"it", "its", "it's", "that", "they", "them", "this"}


def plan(text: str, recent: list[str] | None = None) -> list[tuple[str, dict]]:
    """Which read-only tool calls the caller's words make obvious. `recent` is the
    stock talked about last, so "Why did it move?" still pre-fetches."""
    low = text.lower()
    words = set(_WORD.findall(low))
    # "Which alerts fired this week?" is about alerts, not a stock's week.
    week = bool(words & _WEEK_WORDS or _FEW_DAYS.search(low)) and not words & _HISTORY_WORDS
    calls: list[tuple[str, dict]] = []
    symbols = find_symbols(text)
    if not symbols and (term := asked_term(text)) is not None:
        return [("explain_term", {"term": term})]
    if not symbols and words & {"market", "markets"} and not (words & _FOLLOW_UP) \
            and (not recent or words & {"how", "how's", "overall", "whole"}):
        # "How is the market today?" with no stock named: the one-look overview. After a stock,
        # "What about the market?" still means that stock against the market.
        calls.append(("get_market_overview", {}))
    elif not symbols and recent:
        # "Why did it move?" (a pronoun plus a loose topic word) or "Any news?" / "And the
        # price?" (a clear topic word alone) are about the stock talked about last.
        if (words & _FOLLOW_UP and words & (_TOPIC_WORDS | {"doing", "move", "moved"})) or words & _TOPIC_WORDS \
                or week:
            symbols = recent[:MAX_SYMBOLS]
    if _USUAL.search(low) and (symbols or recent):
        n = _PERCENT.search(low)
        level = {"threshold_pct": float(n[1])} if n and 0.1 <= float(n[1]) <= 50 else {}
        return [("get_usual_moves", {"symbol": s, **level}) for s in (symbols or recent)[:MAX_SYMBOLS]]
    if len(symbols) == 2 and words & _COMPARE_WORDS:
        # "Compare Nvidia and AMD": one tool answers it, so the model needs one round trip.
        calls.append(("compare_stocks", {"symbol_a": symbols[0], "symbol_b": symbols[1]}))
        symbols = []
    for sym in symbols:
        calls.append(("get_quote", {"symbol": sym}))
        if words & _MARKET_WORDS:
            calls.append(("get_market_context", {"symbol": sym}))
        if words & _WHY_WORDS:
            calls.append(("get_news", {"symbol": sym}))
        if week:
            calls.append(("get_week", {"symbol": sym}))
        if words & _EARNINGS_WORDS:
            calls.append(("get_earnings", {"symbol": sym}))
    if words & _ALERT_WORDS:
        calls.append(("list_alerts", {}))
    if words & _WATCH_WORDS:
        calls.append(("list_watchlist", {}))
    if words & _PORTFOLIO_WORDS:
        calls.append(("get_portfolio", {}))
    if words & _HISTORY_WORDS:
        calls.append(("list_alert_history", {}))
    return calls


async def prefetch(ctx: ToolContext, calls: list[tuple[str, dict]], speculative: bool = False,
                   ready: dict | None = None) -> str:
    """Run the planned calls and return a note for the system prompt ('' if none).
    `speculative` marks data fetched on a guess (a bare "yes" to an offer), so the model
    is told it may ignore it. `ready` holds lookups already started from partial words
    (keyed like CallSession._key); those are awaited instead of run again."""
    if not calls:
        return ""
    ready = ready or {}

    async def one(name, args):
        task = ready.get(name + json.dumps(args, sort_keys=True))
        return await task if task is not None else await run_tool(ctx, name, args)
    results = await asyncio.gather(*(one(name, args) for name, args in calls))
    lines = [f"- {name}({json.dumps(args)}) -> {json.dumps(res)}" for (name, args), res in zip(calls, results)]
    if speculative:
        return ("\nPossibly useful data (simulated demo data), fetched because the caller just said yes to your "
                "last question. Use it only if it is what you offered, and then do not call these tools again; "
                "otherwise ignore it:\n" + "\n".join(lines))
    return ("\nData already fetched for this question (simulated demo data). Answer from it and do not "
            "call these tools again for the same stock; call other tools only if still needed:\n"
            + "\n".join(lines))
