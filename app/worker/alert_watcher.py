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

import phonenumbers
from phonenumbers import timezone as phone_timezone

from app import db
from app.agent.speech import clean
from app.config import get_settings
from app.logutil import brief, log_event
from app.market.mock import MockMarket
from app.privacy import PhoneNumber
from app.voice.outbound import OutboundError, place_call
from app.worker import briefing

log = logging.getLogger("watcher")
market = MockMarket()
STUCK_CALLING_S = 15 * 60
# Call ids of the owner's live calls (kept by the WebSocket endpoint). Dialing a phone that is
# already on a call with us gets a busy signal and burns the alert as "missed".
OWNER_ON_LINE: set[str] = set()
PURGE_EVERY_S = 3600
CALLBACK_LATE_S = 3600          # a promised call back that is this late (the server was down) is dropped
_last_purge = 0.0
USERS_ON_LINE: set[int] = set()        # verified guests on a live call, by user id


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


def quiet_for_phone(phone: str, now: float) -> bool:
    """Night where the number is from. A number can span several time zones (all of them must be
    awake), and one with no known zone is never called."""
    s = get_settings()
    zones = phone_timezone.time_zones_for_number(phonenumbers.parse(phone, None))
    if not zones or "Etc/Unknown" in zones:
        return True
    return any(in_quiet_hours(now, z, s.guest_quiet_start_hour, s.guest_quiet_end_hour) for z in zones)


def day_start(now: float, tz: str) -> float:
    local = datetime.fromtimestamp(now, ZoneInfo(tz))
    return local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _gap_words(a: dict) -> str:
    gap = a["change_pct"] - a["spy_change_pct"]
    return f"{abs(gap):.1f}% {'below' if gap < 0 else 'above'} the market"


def _move_words(item: dict) -> str:
    if item.get("earnings_date") is not None:
        when = "today" if (item.get("days_until") or 0) <= 0 else "tomorrow"
        return f"{item['symbol']} reports earnings {when}"
    if item.get("target_price") is not None:
        return f"{item['symbol']} is at ${item['price']:.2f}"
    pct = abs(item["change_pct"])
    return f"{item['symbol']} is {'down' if item['change_pct'] < 0 else 'up'} {pct:.1f}%"


GREETING_OFFER = "Want the details?"
FLAT_PCT = 0.05                 # said as "unchanged"


def market_words(fired: list[dict]) -> str:
    """"Is it just this stock, or everything?" One sentence worked out from the two moves: how big the
    market's move is next to the stock's. Only what the numbers say: never a cause, never advice."""
    a = fired[0] if fired else {}
    mk = a.get("market_pct")
    if mk is None or a.get("kind") == "relative" or a.get("earnings_date") is not None or a.get("symbol") == "SPY":
        return ""                                       # said already, or nothing to compare with
    way = "unchanged" if abs(mk) < FLAT_PCT else f"{'down' if mk < 0 else 'up'} {abs(mk):.1f}%"
    fact, stock = f"the S and P 500 is {way}", a["change_pct"]
    if len(fired) > 1 or abs(stock) < FLAT_PCT:
        return f"T{fact[1:]}."
    if way == "unchanged" or mk * stock < 0:
        return f"That's this stock, not the market: {fact}."
    share, word = abs(mk) / abs(stock), "down" if mk < 0 else "up"
    if share >= 0.5:
        return f"The whole market is {word} too: {fact}."
    if share >= 0.25:
        return f"The market is {word} as well, but less: {fact}."
    return f"That's mostly this stock: the S and P 500 is {word} only {abs(mk):.1f}%."


def alert_greeting(context: dict) -> str:
    """What the caller hears first on an alert call: why we called, whether the whole market moved
    too, and one question. CallSession lets only the first part resist a "Hello?".
    The no-advice rule is enforced by the system prompt for the whole call."""
    fired = context.get("alerts", [])
    market_too = " " + said if (said := market_words(fired)) else ""
    if not fired:
        return clean("StockLens demo alert. How can I help?")
    if context.get("callback"):
        now = " and ".join(_move_words(a) for a in fired[:3])
        stop = " Press 9 to stop these calls." if context.get("guest") else ""
        return clean(f"StockLens demo alert. I'm calling back, as you asked. In simulated data, {now} right now.{stop}{market_too} {GREETING_OFFER}")
    moves = " and ".join(_move_words(a) for a in fired[:3])
    if len(fired) == 1:
        a = fired[0]
        if a.get("earnings_date") is not None:
            why = "your earnings reminder, with a simulated date"
        elif a.get("kind") == "relative":
            why = _gap_words(a) + ", past your alert"
        elif a.get("target_price") is not None:
            why = f"past your alert at ${a['target_price']:.2f}"
        else:
            why = f"past your {a['threshold_pct']:g}% alert"
    else:
        why = "past your alerts"
    stop = " Press 9 to stop these calls." if context.get("guest") else ""
    today = " today" if any(x.get("target_price") is None and x.get("earnings_date") is None
                            for x in fired[:3]) else ""
    return clean(f"StockLens demo alert. In simulated data, {moves}{today}, {why}.{stop}{market_too} {GREETING_OFFER}")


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
        if a.get("kind") == "relative":
            return f"{a['direction']} {a['threshold_pct']:g}% against the S and P 500 (now {_gap_words(a)})"
        return f"{a['direction']} {a['threshold_pct']:g}%"
    lines = [f"- {a['symbol']}: {a['change_pct']:+.1f}% today (simulated"
             + (f", price ${a['price']:.2f}" if a.get("price") is not None else "") + f"), alert was {rule(a)}"
             for a in context.get("alerts", [])]
    who = ("a guest who verified this phone (pressing 9 or saying 'stop calling me' ends these calls)"
           if context.get("guest") else "the owner")
    return (f"\nThis is an outbound alert call to {who}. These alerts fired:\n" + "\n".join(lines)
            + "\nIf asked why, use get_market_context and get_news, and never invent a cause the tools"
              " don't state. Never advise buying or selling.")


def _fired(a: dict, scenario: dict[str, float], today) -> dict | None:
    """The alert with the numbers that fired it, or None."""
    q = market.quote(a["symbol"], scenario)
    spy = market.quote("SPY", scenario).change_pct
    out = {**a, "change_pct": q.change_pct, "price": q.price, "market_pct": spy}
    if a.get("kind") == "earnings":
        e = market.earnings(a["symbol"], today=today)       # the day before (or the day of) the simulated date
        return {**out, "earnings_date": e["date"], "days_until": e["days_until"]} if e["days_until"] <= 1 else None
    if a.get("kind") == "relative":
        met = condition_met(a["direction"], a["threshold_pct"], round(q.change_pct - spy, 2))
        return {**out, "spy_change_pct": spy} if met else None
    met = condition_met(a["direction"], a["threshold_pct"], q.change_pct, q.price, a.get("target_price"))
    return out if met else None


async def _dial(client, phone: str, fired: list[dict], guest_user_id: int | None = None,
                judge: bool = False) -> dict | None:
    """Claim the alerts and place ONE call for them. Returns what happened (None: already claimed)."""
    s = get_settings()
    guest = guest_user_id is not None
    token = secrets.token_urlsafe(24)
    # The job row keeps a guest's number only masked: the real one lives in verified_phones alone.
    fired = await db.claim_alerts_with_job(fired, token, PhoneNumber(phone).masked if guest else phone, guest_user_id)
    if not fired:
        return None
    ids = [a["id"] for a in fired]
    if judge:
        await db.judge_call_rang(guest_user_id)
    if not guest:
        await db.clear_ring_once([a["symbol"] for a in fired])
    try:
        sid = await place_call(client, phone, "alert", token=token, guest=guest, judge=judge)
    except OutboundError as e:
        if e.maybe_placed:
            # The phone may be ringing. Leave the alert 'calling' and the job 'queued':
            # the status callback closes it, or stuck-call recovery does after 15 minutes.
            log_event(log, "alert_call_unknown", alerts=ids, reason=e.reason)
            return {"alerts": ids, "error": e.reason}
        # Couldn't dial (limit reached, Twilio error): count it as an unanswered attempt.
        await db.set_job_state(token, "failed")
        await db.finish_alert_call(ids, False, s.alert_max_attempts, s.alert_retry_minutes * 60)
        log_event(log, "alert_call_failed", alerts=ids, reason=e.reason, guest=guest)
        return {"alerts": ids, "error": e.reason}
    log_event(log, "alert_call_placed", alerts=ids, call=sid, guest=guest)
    return {"alerts": ids, "call": sid}


async def _check_guests(client, now: float, scenario: dict[str, float], today) -> list[dict]:
    """Verified guests. Never at night where they live, whatever the admin forces, and never
    while they are on the line with us. One exception: the single call a judge asked for just now."""
    if not get_settings().twilio_verify_service_sid:
        return []
    judges = await db.judge_calls_due()
    by_user: dict[int, list[dict]] = defaultdict(list)
    for a in await db.guest_alerts_to_watch(now):
        uid = a["user_id"]
        if uid in USERS_ON_LINE:
            continue
        if quiet_for_phone(a["phone"], now) and judges.get(uid) != a["symbol"]:
            continue
        own = {**scenario, **await db.active_overrides(uid)}
        if (hit := _fired(a, own, today)) is not None:
            by_user[uid].append(hit)
    done = [await _dial(client, fired[0]["phone"], fired, uid, judge=uid in judges) for uid, fired in by_user.items()]
    return [d for d in done if d is not None]


async def _place_callbacks(client, now: float, scenario: dict[str, float]) -> list[dict]:
    """"Call me back in 10 minutes": one more call about the same alerts, with the numbers of now. The
    alerts themselves stay as they were, whether or not it is answered."""
    s, done = get_settings(), []
    for row in await db.callbacks_due(now):
        uid, guest = row["user_id"], bool(row["guest"])
        if (uid in USERS_ON_LINE) if guest else OWNER_ON_LINE:
            continue                                            # wait until they hang up
        if not await db.take_callback(uid, row["due_at"]):
            continue
        phone = await db.verified_phone(uid) if guest else s.owner_phone
        if phone is None or now - row["due_at"] > CALLBACK_LATE_S or (not guest and await db.calls_paused(phone, now)):
            log_event(log, "call_back_dropped", late_s=int(now - row["due_at"]), guest=guest)
            continue
        judge = guest and await db.is_judge(uid)
        own = {**scenario, **await db.active_overrides(uid)}
        alerts = []
        for a in row["alerts"]:
            q = market.quote(a["symbol"], own)
            alerts.append({**a, "change_pct": q.change_pct, "price": q.price,
                           "market_pct": market.quote("SPY", own).change_pct})
        token = secrets.token_urlsafe(24)
        await db.create_job(token, PhoneNumber(phone).masked if guest else phone, "alert",
                            {"alerts": alerts, "callback": True, **({"guest": True, "user_id": uid} if guest else {})})
        try:
            sid = await place_call(client, phone, "alert", token=token, guest=guest, judge=judge)
            log_event(log, "call_back_placed", call=sid, guest=guest)
            done.append({"callback": [a["id"] for a in alerts], "call": sid})
        except OutboundError as e:
            log_event(log, "call_back_failed", reason=e.reason, guest=guest)
            if not e.maybe_placed:
                await db.set_job_state(token, "failed")
            done.append({"callback": [a["id"] for a in alerts], "error": e.reason})
    return done


async def check_once(client, force: bool = False, now: float | None = None) -> list[dict]:
    """One pass. Returns what it did (for logs and the admin endpoint)."""
    s = get_settings()
    now = time.time() if now is None else now
    await db.purge_expired(now)
    global _last_purge
    if now - _last_purge >= PURGE_EVERY_S:
        _last_purge = now
        await db.purge_old(now, s.data_retention_days)
    await db.rearm_alerts(day_start(now, s.quiet_tz), now - STUCK_CALLING_S)
    scenario = await db.active_overrides()
    today = datetime.fromtimestamp(now, timezone.utc).date()
    done = await _place_callbacks(client, now, scenario)
    done += await _check_guests(client, now, scenario, today)

    if OWNER_ON_LINE:
        return done + [{"skipped": "owner_on_call"}]        # nothing is claimed; a later pass rings
    requested = await db.ring_once_symbols(now)      # "Run the Nvidia demo": may ring in quiet hours, once
    quiet = not force and in_quiet_hours(now, s.quiet_tz, s.quiet_start_hour, s.quiet_end_hour)
    if quiet and not requested:
        return done + [{"skipped": "quiet_hours"}]
    by_phone: dict[str, list[dict]] = defaultdict(list)
    for a in await db.alerts_to_watch(now):
        if quiet and (a["symbol"] not in requested or a.get("kind") != "pct"):
            continue
        if (hit := _fired(a, scenario, today)) is not None:
            by_phone[a["phone"]].append(hit)
    for phone, fired in by_phone.items():
        if (result := await _dial(client, phone, fired)) is not None:
            done.append(result)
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
        except Exception as e:  # noqa: BLE001
            log.error("watcher pass failed err=%s", brief(e))   # keep watching; one bad pass must not stop it
        await asyncio.sleep(s.watch_interval_s)

