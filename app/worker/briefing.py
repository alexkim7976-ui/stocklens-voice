"""Morning briefing: on weekdays, one short call to the owner with the day's moves.

It rides on the alert call's rails, so the same protections apply without new code paths:
- only OWNER_PHONE is ever dialed, under the same daily outbound limit (place_call),
- the answer URL carries a one-time job token,
- voicemail hears nothing about the owner's stocks,
- an unanswered call is retried after ALERT_RETRY_MINUTES, up to ALERT_MAX_ATTEMPTS, and
  only inside the two-hour window after BRIEFING_HOUR,
- it never rings during an alert call or while the owner paused calls, and never in quiet hours (the settings reject a
  BRIEFING_HOUR inside them).

Off unless BRIEFING_ENABLED=true. The stocks are the owner's alert stocks first, then
BRIEFING_SYMBOLS, three at most, because the greeting can't be interrupted and must stay short.
"""
import logging
import secrets
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from app import db
from app.agent.speech import clean
from app.config import get_settings
from app.logutil import log_event
from app.market.mock import MockMarket
from app.voice.outbound import OutboundError, place_call

log = logging.getLogger("briefing")
market = MockMarket()
WINDOW_S = 2 * 3600
MAX_STOCKS = 3
STUCK_S = 15 * 60
FLAT_PCT = 0.05


def in_briefing_window(now: float, tz: str, hour: int) -> bool:
    """Monday to Friday, from `hour`:00 local time for two hours."""
    local = datetime.fromtimestamp(now, ZoneInfo(tz))
    if local.weekday() >= 5:
        return False
    start = local.replace(hour=hour, minute=0, second=0, microsecond=0)
    return 0 <= (local - start).total_seconds() < WINDOW_S


def _day_start(now: float, tz: str) -> float:
    return datetime.fromtimestamp(now, ZoneInfo(tz)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _move_words(q: dict) -> str:
    if abs(q["change_pct"]) < FLAT_PCT:
        return f"{q['symbol']} is flat"
    return f"{q['symbol']} is {'down' if q['change_pct'] < 0 else 'up'} {abs(q['change_pct']):.1f}%"


def briefing_greeting(context: dict) -> str:
    """What the owner hears first. Not interruptible, so: why we called, the moves (biggest
    first), one question. The no-advice rule is enforced by the system prompt for the call."""
    hello = "Good morning" if context.get("hour", 9) < 12 else "Hello"
    quotes = sorted(context.get("quotes", []), key=lambda q: -abs(q["change_pct"]))[:MAX_STOCKS]
    if not quotes:
        return clean(f"{hello}, this is your StockLens demo briefing. Which stock would you like to hear about?")
    words = [_move_words(q) for q in quotes]
    moves = words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]
    return clean(f"{hello}, this is your StockLens demo briefing. In simulated data today, {moves}. "
                 "Want the market comparison?")


def briefing_note(context: dict) -> str:
    """Told to the model on a briefing call so it knows why it called."""
    lines = [f"- {q['symbol']}: {q['change_pct']:+.1f}% today (simulated)" for q in context.get("quotes", [])]
    spy = context.get("spy_change_pct")
    if spy is not None:
        lines.append(f"- S and P 500 ETF: {spy:+.1f}% today (simulated)")
    return ("\nThis is an outbound morning briefing call to the owner. The greeting already gave these moves:\n"
            + "\n".join(lines)
            + "\nIf asked why a stock moved, use get_market_context and get_news, and never invent a cause the"
              " tools don't state. Never advise buying or selling.")


async def build_context(now: float) -> dict:
    s = get_settings()
    # The owner's watchlist first, then their alert stocks, then BRIEFING_SYMBOLS.
    symbols = list(dict.fromkeys(await db.owner_watchlist_symbols(s.owner_phone)
                                 + await db.owner_alert_symbols(s.owner_phone) + s.briefing_symbol_list))[:MAX_STOCKS]
    scenario = await db.active_overrides()
    quotes = []
    for sym in symbols:
        q = market.quote(sym, scenario)
        quotes.append({"symbol": sym, "change_pct": q.change_pct, "price": q.price})
    return {"hour": datetime.fromtimestamp(now, ZoneInfo(s.quiet_tz)).hour, "quotes": quotes,
            "spy_change_pct": market.quote("SPY", scenario).change_pct}


async def _dial(client, token: str, context: dict | None = None) -> dict:
    s = get_settings()
    try:
        sid = await place_call(client, s.owner_phone, "briefing", context=context, token=token)
    except OutboundError as e:
        if not e.maybe_placed and token is not None:
            await db.set_job_state(token, "failed")          # counts as today's attempt; retried later
        log_event(log, "briefing_call_failed", reason=e.reason)
        return {"briefing": "unknown" if e.maybe_placed else "failed", "error": e.reason}
    log_event(log, "briefing_call_placed", call=sid)
    return {"briefing": "placed", "call": sid}


async def maybe_call(client, now: float | None = None) -> dict | None:
    """Called on every watcher pass. Places today's briefing call if it is due. Returns what
    it did, or None when nothing was due."""
    s = get_settings()
    now = time.time() if now is None else now
    if not s.briefing_enabled or not in_briefing_window(now, s.quiet_tz, s.briefing_hour):
        return None
    if await db.calls_paused(s.owner_phone, now):
        return {"briefing": "paused"}          # "Don't call me today" (propose_pause_alerts)
    context = await build_context(now)
    token = secrets.token_urlsafe(24)
    # Decide and create the job in one transaction, so two passes can never both call.
    if not await db.claim_briefing_job(token, s.owner_phone, context, now, _day_start(now, s.quiet_tz),
                                       s.alert_max_attempts, s.alert_retry_minutes * 60, STUCK_S):
        return None
    return await _dial(client, token)


async def place_scheduled(client, now: float | None = None) -> list[dict]:
    """Voice-scheduled one-off briefings ("Call me tomorrow at 8"), placed when due. While the
    owner has paused calls, due rows stay pending and ring once calls are resumed."""
    s = get_settings()
    now = time.time() if now is None else now
    if await db.calls_paused(s.owner_phone, now):
        return []
    out = []
    for row in await db.claim_due_scheduled(now):
        token = secrets.token_urlsafe(24)
        await db.create_job(token, s.owner_phone, "briefing", await build_context(now))
        result = await _dial(client, token)
        log_event(log, "scheduled_briefing", label=row["label"], **{k: v for k, v in result.items() if k != "briefing"})
        out.append({"scheduled_briefing": "placed" if result.get("briefing") == "placed" else "failed",
                    "label": row["label"], **({"call": result["call"]} if "call" in result else {})})
    return out


async def call_now(client) -> dict:
    """Admin demo trigger: a briefing call right now, whatever the time or switch. Still
    only to OWNER_PHONE and still under the daily outbound limit."""
    token = secrets.token_urlsafe(24)
    await db.create_job(token, get_settings().owner_phone, "briefing", await build_context(time.time()))
    return await _dial(client, token)
