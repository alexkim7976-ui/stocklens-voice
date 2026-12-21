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

from app.agent.tools import ToolContext, _NAME_TO_SYMBOL, run_tool
from app.market.mock import BASE, STOCKS

MAX_SYMBOLS = 2
_WORD = re.compile(r"[a-z0-9&$']+")
_ALERT_WORDS = {"alert", "alerts", "notify"}
_WATCH_WORDS = {"watchlist", "watching", "watch"}
_WHY_WORDS = {"why", "news", "happened", "happening", "headline", "headlines", "reason"}
_MARKET_WORDS = {"market", "markets", "s&p", "nasdaq", "compare", "compared", "sector", "why"}


def find_symbols(text: str) -> list[str]:
    """Stocks mentioned by ticker ("NVDA", "$aapl") or name ("Nvidia"), in order."""
    low = text.lower()
    found: list[str] = []
    for word in _WORD.findall(low):
        sym = word.lstrip("$").upper()
        if sym in STOCKS and sym not in found:
            found.append(sym)
    for name, sym in _NAME_TO_SYMBOL.items():
        if sym in STOCKS and sym not in found and re.search(rf"\b{re.escape(name)}\b", low):
            found.append(sym)
    return [s for s in found if s in BASE][:MAX_SYMBOLS]


_TOPIC_WORDS = _MARKET_WORDS | _WHY_WORDS | {"price"}
_FOLLOW_UP = {"it", "its", "it's", "that", "they", "them", "this"}


def plan(text: str, recent: list[str] | None = None) -> list[tuple[str, dict]]:
    """Which read-only tool calls the caller's words make obvious. `recent` is the
    stock talked about last, so "Why did it move?" still pre-fetches."""
    words = set(_WORD.findall(text.lower()))
    calls: list[tuple[str, dict]] = []
    symbols = find_symbols(text)
    if not symbols and recent:
        # "Why did it move?" (a pronoun plus a loose topic word) or "Any news?" / "And the
        # price?" (a clear topic word alone) are about the stock talked about last.
        if (words & _FOLLOW_UP and words & (_TOPIC_WORDS | {"doing", "move", "moved"})) or words & _TOPIC_WORDS:
            symbols = recent[:MAX_SYMBOLS]
    for sym in symbols:
        calls.append(("get_quote", {"symbol": sym}))
        if words & _MARKET_WORDS:
            calls.append(("get_market_context", {"symbol": sym}))
        if words & _WHY_WORDS:
            calls.append(("get_news", {"symbol": sym}))
    if words & _ALERT_WORDS:
        calls.append(("list_alerts", {}))
    if words & _WATCH_WORDS:
        calls.append(("list_watchlist", {}))
    return calls


async def prefetch(ctx: ToolContext, calls: list[tuple[str, dict]], speculative: bool = False) -> str:
    """Run the planned calls and return a note for the system prompt ('' if none).
    `speculative` marks data fetched on a guess (a bare "yes" to an offer), so the model
    is told it may ignore it."""
    if not calls:
        return ""
    results = await asyncio.gather(*(run_tool(ctx, name, args) for name, args in calls))
    lines = [f"- {name}({json.dumps(args)}) -> {json.dumps(res)}" for (name, args), res in zip(calls, results)]
    if speculative:
        return ("\nPossibly useful data (simulated demo data), fetched because the caller just said yes to your "
                "last question. Use it only if it is what you offered, and then do not call these tools again; "
                "otherwise ignore it:\n" + "\n".join(lines))
    return ("\nData already fetched for this question (simulated demo data). Answer from it and do not "
            "call these tools again for the same stock; call other tools only if still needed:\n"
            + "\n".join(lines))
