"""Background alert watcher: checks armed alerts and calls the owner when one fires.

Flow per pass:
  1. Re-arm alerts that fired on an earlier day, and recover alerts stuck in 'calling'.
  2. Outside quiet hours (or when forced by the admin demo trigger), read the
     simulated market, including any admin "market events".
  3. For each owner phone, collect the alerts whose condition is met and claim them
     atomically (armed -> calling), so two passes can never call twice.
  4. Place ONE call per phone covering all of its fired alerts. If Twilio refuses
     the call, the alerts go back to armed with a retry delay.
  5. /voice/status later closes the call: answered -> triggered for today,
     unanswered -> retry after a delay, up to ALERT_MAX_ATTEMPTS.
"""
import asyncio
import logging
import secrets
import time
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app import db
from app.agent.speech import clean
from app.config import get_settings
from app.logutil import log_event
from app.market.mock import MockMarket
from app.voice.outbound import OutboundError, place_call
from app.worker import briefing

log = logging.getLogger("watcher")
market = MockMarket()
STUCK_CALLING_S = 15 * 60
# Call ids of the owner's live calls (kept by the WebSocket endpoint). Dialing a phone that is
# already on a call with us gets a busy signal and burns the alert as "missed".
OWNER_ON_LINE: set[str] = set()


def condition_met(direction: str, threshold_pct: float | None, change_pct: float,
                  price: float | None = None, target_price: float | None = None) -> bool:
    if target_price is not None:
        if price is None:
            return False
        return price >= target_price if direction == "up" else price <= target_price
    if direction == "down":
        return change_pct <= -threshold_pct
    if direction == "up":
        return change_pct >= threshold_pct
    return abs(change_pct) >= threshold_pct


def in_quiet_hours(now: float, tz: str, start: int, end: int) -> bool:
    hour = datetime.fromtimestamp(now, ZoneInfo(tz)).hour
    if start == end:
        return False
    if start > end:                     # wraps past midnight, e.g. 22 -> 8
        return hour >= start or hour < end
    return start <= hour < end


def day_start(now: float, tz: str) -> float:
    local = datetime.fromtimestamp(now, ZoneInfo(tz))
    return local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _move_words(item: dict) -> str:
    if item.get("earnings_date") is not None:
        when = "today" if (item.get("days_until") or 0) <= 0 else "tomorrow"
        return f"{item['symbol']} reports earnings {when}"
    if item.get("target_price") is not None:
        return f"{item['symbol']} is at ${item['price']:.2f}"
    pct = abs(item["change_pct"])
    return f"{item['symbol']} is {'down' if item['change_pct'] < 0 else 'up'} {pct:.1f}%"


GREETING_OFFER = "Want me to compare it with the market?"


def alert_greeting(context: dict) -> str:
    """What the caller hears first on an alert call. This part can't be interrupted (so
    "Hello?" doesn't cut it off), so it holds only why we called and one question.
    The no-advice rule is enforced by the system prompt for the whole call."""
    fired = context.get("alerts", [])
    if not fired:
        return clean("StockLens demo alert. How can I help?")
    moves = " and ".join(_move_words(a) for a in fired[:3])
    if len(fired) == 1:
        a = fired[0]
        if a.get("earnings_date") is not None:
            why = "your earnings reminder, with a simulated date"
        elif a.get("target_price") is not None:
            why = f"past your alert at ${a['target_price']:.2f}"
        else:
            why = f"past your {a['threshold_pct']:g}% alert"
        offer = GREETING_OFFER
    else:
        why = "past your alerts"
        offer = "Want me to compare them with the market?"
    today = " today" if any(x.get("target_price") is None and x.get("earnings_date") is None
                            for x in fired[:3]) else ""
    return clean(f"StockLens demo alert. In simulated data, {moves}{today}, {why}. {offer}")


def missed_summary(items: list[dict]) -> str:
    """Alerts whose call nobody answered, for the owner's next PIN call (three at most)."""
    if not items:
        return ""
    parts = []
    for a in items[:3]:
        if a.get("earnings_date") is not None:
            parts.append(f"{a['symbol']} has earnings coming up (your reminder; the date is simulated)")
        elif a.get("target_price") is not None:
            parts.append(f"{a['symbol']} was at ${a['price']:.2f}, past your alert at ${a['target_price']:.2f}")
        else:
            word = "down" if a["change_pct"] < 0 else "up"
            parts.append(f"{a['symbol']} was {word} {abs(a['change_pct']):.1f}%, past your {a['threshold_pct']:g}% alert")
    calls = "an alert call" if len(items) == 1 else "alert calls"
    return (f"While you were away, {calls} didn't reach you: in simulated data, " + ", and ".join(parts) + ".")


def alert_note(context: dict) -> str:
    """Told to the model on an alert call so it knows why it called."""
    def rule(a: dict) -> str:
        if a.get("earnings_date") is not None:
            return f"an earnings reminder (simulated date {a['earnings_date']})"
        if a.get("target_price") is not None:
            side = "at or above" if a["direction"] == "up" else "at or below"
            return f"price alert at ${a['target_price']:.2f} ({side})"
        return f"{a['direction']} {a['threshold_pct']:g}%"
    lines = [f"- {a['symbol']}: {a['change_pct']:+.1f}% today (simulated"
             + (f", price ${a['price']:.2f}" if a.get("price") is not None else "") + f"), alert was {rule(a)}"
             for a in context.get("alerts", [])]
    return ("\nThis is an outbound alert call to the owner. These alerts fired:\n" + "\n".join(lines)
            + "\nIf asked why, use get_market_context and get_news, and never invent a cause the tools"
              " don't state. Never advise buying or selling.")


async def check_once(client, force: bool = False, now: float | None = None) -> list[dict]:
    """One pass. Returns what it did (for logs and the admin endpoint)."""
    s = get_settings()
    now = time.time() if now is None else now
    await db.rearm_alerts(day_start(now, s.quiet_tz), now - STUCK_CALLING_S)
    if OWNER_ON_LINE:
        return [{"skipped": "owner_on_call"}]        # nothing is claimed; a later pass rings
    requested = await db.ring_once_symbols(now)      # "Run the Nvidia demo": may ring in quiet hours, once
    quiet = not force and in_quiet_hours(now, s.quiet_tz, s.quiet_start_hour, s.quiet_end_hour)
    if quiet and not requested:
        return [{"skipped": "quiet_hours"}]

    scenario = await db.active_overrides()
    today = datetime.fromtimestamp(now, timezone.utc).date()
    by_phone: dict[str, list[dict]] = defaultdict(list)
    for a in await db.alerts_to_watch(now):
        if quiet and (a["symbol"] not in requested or a.get("kind") != "pct"):
            continue
        q = market.quote(a["symbol"], scenario)
        if a.get("kind") == "earnings":
            e = market.earnings(a["symbol"], today=today)
            if e["days_until"] <= 1:          # the day before (or the day of) the simulated date
                by_phone[a["phone"]].append({**a, "change_pct": q.change_pct, "price": q.price,
                                             "earnings_date": e["date"], "days_until": e["days_until"]})
            continue
        if condition_met(a["direction"], a["threshold_pct"], q.change_pct, q.price, a.get("target_price")):
            by_phone[a["phone"]].append({**a, "change_pct": q.change_pct, "price": q.price})

    done = []
    for phone, fired in by_phone.items():
        token = secrets.token_urlsafe(24)
        fired = await db.claim_alerts_with_job(fired, token, phone)   # claim + job, atomically
        if not fired:
            continue
        ids = [a["id"] for a in fired]
        await db.clear_ring_once([a["symbol"] for a in fired])
        try:
            sid = await place_call(client, phone, "alert", token=token)
        except OutboundError as e:
            if e.maybe_placed:
                # The phone may be ringing. Leave the alert 'calling' and the job 'queued':
                # the status callback closes it, or stuck-call recovery does after 15 minutes.
                log_event(log, "alert_call_unknown", alerts=ids, reason=e.reason)
                done.append({"alerts": ids, "error": e.reason})
                continue
            # Couldn't dial (limit reached, Twilio error): count it as an unanswered attempt.
            await db.set_job_state(token, "failed")
            await db.finish_alert_call(ids, False, s.alert_max_attempts, s.alert_retry_minutes * 60)
            log_event(log, "alert_call_failed", alerts=ids, reason=e.reason)
            done.append({"alerts": ids, "error": e.reason})
            continue
        log_event(log, "alert_call_placed", alerts=ids, call=sid)
        done.append({"alerts": ids, "call": sid})
    if quiet:
        return done
    # After the alerts, so an alert that fired in this pass rings first; the briefing sees
    # the alert call in progress and waits for a later pass.
    for placed in await briefing.place_scheduled(client, now):
        done.append(placed)
    morning = await briefing.maybe_call(client, now)
    if morning is not None:
        done.append(morning)
    return done


async def run_forever(app) -> None:
    s = get_settings()
    log_event(log, "watcher_started", interval_s=s.watch_interval_s)
    while True:
        try:
            await check_once(app.state.twilio)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("watcher pass failed")   # keep watching; one bad pass must not stop it
        await asyncio.sleep(s.watch_interval_s)

