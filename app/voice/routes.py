"""Twilio webhooks (all signature-verified), outbound calls and admin demo controls."""
import logging
import re
import time

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response

from app import db, judges, live
from app.agent.i18n import line
from app.agent.tools import normalize_symbol
from app.config import get_settings
from app.logutil import log_event
from app.privacy import PhoneNumber
from app.market.mock import BASE, STOCKS
from app.security import require_admin, require_twilio_form
from app.voice.outbound import OutboundError, place_call
from app.voice.ws import call_is_over
from app.voice.session import GREETINGS, OPENINGS, SESSIONS, judge_greeting, resume_greeting
from app.voice.twiml import NOT_CONNECTED, ask_for_code, hangup, relay_twiml, remember, say_and_hangup
from app.worker import briefing
from app.worker.alert_watcher import alert_greeting, check_once

router = APIRouter()
log = logging.getLogger("voice")
DAY = 86_400
FINAL = {"completed", "busy", "failed", "no-answer", "canceled"}
GATE_PER_PHONE_PER_DAY = 5      # so one phone can't use up the judges' door


def caller_of(form: dict) -> PhoneNumber:
    """Who is calling. A call that came through the browser page's TwiML App has no phone number,
    whatever its fields say."""
    claimed = PhoneNumber(form.get("From", ""))
    if form.get("ApplicationSid") and not claimed.is_browser:
        return PhoneNumber("client:web-unknown")
    return claimed


def vouched_for(form: dict) -> bool:
    """The phone network signed this caller ID at the highest level (STIR/SHAKEN "A"): the caller
    really holds the number. Calls from abroad and many VoIP calls carry no such proof."""
    return not caller_of(form).is_browser and re.fullmatch(r"TN-Validation-Passed(-Diverted|-Passthrough)?-A(-Diverted|-Passthrough)?",
                        form.get("StirVerstat", "")) is not None


def talk(call_sid: str, greeting: str, params: dict[str, str], greeting_interruptible: str = "any",
         slow: bool = False) -> Response:
    """Start the conversation."""
    remember(call_sid, greeting, params, greeting_interruptible, slow)
    return xml(relay_twiml(greeting, params, greeting_interruptible, slow))


def xml(body: str) -> Response:
    return Response(content=body, media_type="application/xml")


# ---------------- inbound ----------------

@router.post("/voice/incoming")
async def incoming(form: dict = Depends(require_twilio_form)):
    s = get_settings()
    caller, call_sid = caller_of(form), form.get("CallSid", "")
    if form.get("AccountSid") != s.twilio_account_sid or not call_sid:
        raise HTTPException(status_code=403)
    # A browser token is good for ten minutes; two calls cover a retry without letting it loop.
    per_caller = 2 if caller.is_browser else s.inbound_per_caller_per_day
    if not (await db.rate_allow(caller.rate_key("inbound:caller"), per_caller, DAY)
            and await db.rate_allow("inbound:global", s.inbound_global_per_day, DAY)
            and await db.inbound_seconds(time.time(), s.max_call_seconds) < s.inbound_minutes_per_day * 60):
        log_event(log, "inbound_limited", caller=caller.masked)
        # A judge can still get in, so nobody can close the demo to them by calling a lot.
        # Numbers the phone network vouches for wait in their own line: faked ones can't use it up.
        line_key = "judge:gate:vouched" if vouched_for(form) else "judge:gate"
        if (s.judge_code and not caller.is_browser
                and await db.rate_allow(caller.rate_key("judge:gate"), GATE_PER_PHONE_PER_DAY, DAY)
                and await db.rate_allow(line_key, s.judge_gate_per_day, DAY)):
            return xml(ask_for_code(line("gate")))
        return xml(say_and_hangup(line("gate_closed")))
    # Caller ID can be spoofed, so the owner's number only OFFERS the PIN; the call stays a
    # guest call until the PIN is typed (CallSession.on_dtmf).
    mode = "owner_inbound" if s.owner_pin and caller == s.owner_phone else "inbound"
    key, resumed = None, []
    attested = vouched_for(form)
    if mode == "inbound" and s.resume_minutes and caller.identifies_one_caller:
        key = caller.rate_key("resume")
        # Only a proven number hears what was talked about: caller ID can be faked.
        resumed = await db.take_resume(key, time.time()) if attested else []
    await db.register_call(call_sid, "inbound", mode, caller_key=key, resume_symbols=resumed, attested=attested,
                           from_browser=caller.is_browser)
    if caller.is_browser:
        live.expect(call_sid, live.captions_key(caller.e164.removeprefix("client:")))
    log_event(log, "inbound_call", call=call_sid, caller=caller.masked, mode=mode)
    return talk(call_sid, resume_greeting(resumed) if resumed else GREETINGS[mode], {"mode": mode})


@router.post("/voice/judge-gate")
async def judge_gate(request: Request, form: dict = Depends(require_twilio_form)):
    """Keypad digits from a caller who was told the public demo is used up."""
    s = get_settings()
    caller, call_sid = caller_of(form), form.get("CallSid", "")
    if form.get("AccountSid") != s.twilio_account_sid or not call_sid or caller.is_browser:
        raise HTTPException(status_code=403)
    result = await judges.check_code(caller, form.get("Digits", ""))
    if result == "wrong":
        return xml(ask_for_code(line("gate_wrong")))
    if result != "ok" or not await db.rate_allow("inbound:judges", s.judge_inbound_per_day, DAY):
        return xml(say_and_hangup(line("gate_closed")))
    await db.register_call(call_sid, "inbound", "judge_inbound", attested=vouched_for(form))
    log_event(log, "judge_let_in", call=call_sid)
    return talk(call_sid, await judge_greeting(caller, _twilio_client(request)), {"mode": "judge_inbound"})


# ---------------- outbound ----------------

def _twilio_client(request: Request):
    return request.app.state.twilio


@router.post("/admin/call", dependencies=[Depends(require_admin)])
async def admin_call(request: Request, to: str | None = Body(default=None, embed=True)):
    """Test call to the owner's phone."""
    try:
        sid = await place_call(_twilio_client(request), to or get_settings().owner_phone, "outbound_test")
    except OutboundError as e:
        raise HTTPException(status_code=e.code, detail=e.reason)
    return {"ok": True, "call_sid": sid}


@router.post("/voice/outbound-answer")
async def outbound_answer(job: str = "", form: dict = Depends(require_twilio_form)):
    s = get_settings()
    call_sid = form.get("CallSid", "")
    if form.get("AccountSid") != s.twilio_account_sid or not call_sid or not job:
        return xml(hangup())
    answered_by = form.get("AnsweredBy", "human")
    is_machine = answered_by.startswith("machine") or answered_by == "fax"
    info = await db.get_job(job)
    if info is None or not await db.claim_job(job, call_sid, "machine" if is_machine else "answered"):
        log.warning("outbound answer for unknown/used job")
        return xml(hangup())
    if is_machine:
        # Never read personal or financial details to a voicemail box.
        return xml(say_and_hangup("Hello, this is StockLens Voice. Goodbye."))
    mode = "guest_alert" if info["context"].get("guest") else info["mode"]
    person = info["context"]["user_id"] if mode == "guest_alert" else await db.owner_user(s.owner_phone)
    slow = bool((await db.person_prefs(person))["slow"])            # they asked for it on an earlier call
    await db.register_call(call_sid, "outbound", mode, job_token=job)
    if mode in OPENINGS and s.machine_detection == "Enable" and "AnsweredBy" not in form:
        # Twilio is still deciding whether a person picked up: say who is calling now, and the rest
        # when /voice/answered-by knows.
        await db.start_screening(call_sid)
        return talk(call_sid, OPENINGS[mode], {"mode": mode}, greeting_interruptible="none", slow=slow)
    if mode in ("alert", "guest_alert"):
        greeting = alert_greeting(info["context"])
    elif mode == "briefing":
        greeting = briefing.briefing_greeting(info["context"])
    else:
        greeting = GREETINGS["outbound_test"]
    return talk(call_sid, greeting, {"mode": mode}, greeting_interruptible="none", slow=slow)


@router.post("/voice/answered-by", status_code=204)
async def answered_by(job: str = "", form: dict = Depends(require_twilio_form)):
    """Twilio's verdict on a call we placed, while the call is already going on."""
    call_sid, verdict = form.get("CallSid", ""), form.get("AnsweredBy", "unknown")
    if form.get("AccountSid") != get_settings().twilio_account_sid or not job \
            or not await db.save_verdict(call_sid, job, verdict):
        return Response(status_code=204)
    session = SESSIONS.get(call_sid)
    talked = session is not None and session.surely_a_person       # then a late "machine" is a wrong guess
    if (verdict.startswith("machine") or verdict == "fax") and not talked:
        await db.set_job_state(job, "machine")             # so the alert counts as not heard
    log_event(log, "answered_by", call=call_sid, verdict=verdict[:20])
    if session is not None:
        await session.on_verdict(verdict)
    return Response(status_code=204)


@router.post("/voice/status")
async def status(job: str = "", form: dict = Depends(require_twilio_form)):
    s = get_settings()
    final = form.get("CallStatus", "")
    if final in FINAL and form.get("AccountSid", s.twilio_account_sid) == s.twilio_account_sid:
        await call_is_over(form.get("CallSid", ""))
    info = await db.get_job(job) if job else None
    if info is not None:
        answered = info["state"] == "answered"      # a person picked up (not voicemail, not no-answer)
        if answered and info["call_sid"]:
            call = await db.get_call(info["call_sid"])
            answered = call is None or call["screening"] != 1      # hung up before hearing why we called
        if info["state"] == "queued":               # never answered: busy / no-answer / failed
            await db.set_job_state(job, "failed")
        elif answered and final == "completed":
            await db.set_job_state(job, "completed")
        if info["mode"] == "alert" and not info["context"].get("callback"):    # a call back leaves the alert alone
            ids = [a["id"] for a in info["context"].get("alerts", [])]
            await db.finish_alert_call(ids, answered, s.alert_max_attempts, s.alert_retry_minutes * 60,
                                       job_token=job)
            if answered:
                await db.alerts_heard(ids)          # anything missed earlier was just heard
            elif not info["context"].get("guest"):
                await db.record_missed(job)         # read to the owner after their PIN
            log_event(log, "alert_call_closed", alerts=ids, answered=answered, status=final)
    log_event(log, "call_status", call=form.get("CallSid", ""), status=final,
              duration=form.get("CallDuration"))
    return Response(status_code=204)


# ---------------- demo controls (admin only) ----------------

@router.post("/admin/market", dependencies=[Depends(require_admin)])
async def set_market_event(symbol: str = Body(...), change_pct: float = Body(...), minutes: int = Body(30)):
    """Simulate a market move, e.g. NVDA -6.2% for 30 minutes. Everyone sees it."""
    sym = normalize_symbol(symbol)
    if sym not in BASE:
        raise HTTPException(status_code=400, detail="unsupported symbol")
    if not (-30 <= change_pct <= 30) or not (1 <= minutes <= 240):
        raise HTTPException(status_code=400, detail="change_pct must be -30..30 and minutes 1..240")
    await db.set_override(sym, change_pct, minutes)
    log_event(log, "market_event_set", symbol=sym, change_pct=change_pct, minutes=minutes)
    return {"ok": True, "symbol": sym, "change_pct": change_pct, "minutes": minutes}


@router.delete("/admin/market", dependencies=[Depends(require_admin)])
async def clear_market_events():
    await db.clear_overrides()
    return {"ok": True}


@router.post("/admin/alerts/reset", dependencies=[Depends(require_admin)])
async def reset_alerts(symbol: str | None = Body(default=None), alert_id: int | None = Body(default=None)):
    """Re-arm the owner's fired demo alerts so the demo can run again. Needs a symbol or an alert id."""
    sym = None
    if symbol is not None:
        sym = normalize_symbol(symbol)
        if sym not in BASE:
            raise HTTPException(status_code=400, detail="unsupported symbol")
    if sym is None and alert_id is None:
        raise HTTPException(status_code=400, detail="give a symbol or an alert_id")
    result = await db.reset_demo_alerts(get_settings().owner_phone, sym, alert_id)
    log_event(log, "alerts_reset", **result)
    return result


@router.post("/admin/alerts/check-now", dependencies=[Depends(require_admin)])
async def check_alerts_now(request: Request, force: bool = False):
    """Run one watcher pass now. force=true ignores quiet hours (for a live demo)."""
    return {"results": await check_once(_twilio_client(request), force=force)}


@router.post("/admin/briefing/call-now", dependencies=[Depends(require_admin)])
async def briefing_call_now(request: Request):
    """Place the morning briefing call to the owner right now (for a live demo)."""
    result = await briefing.call_now(_twilio_client(request))
    if result["briefing"] == "failed":
        raise HTTPException(status_code=502, detail=result["error"])
    return {"ok": True, **result}


@router.post("/admin/demo/alert", dependencies=[Depends(require_admin)])
async def demo_alert(request: Request, symbol: str = Body(...), change_pct: float = Body(...),
                     minutes: int = Body(30)):
    """The whole alert demo in one press (the dashboard's button): a market event for the stock,
    an owner alert for it if there is none, re-arm it if it already fired, then one watcher pass
    that ignores quiet hours. Still only calls OWNER_PHONE, under the daily outbound limit."""
    sym = normalize_symbol(symbol)
    if sym not in STOCKS:
        raise HTTPException(status_code=400, detail="pick one of the demo stocks")
    if not (1 <= abs(change_pct) <= 30) or not (1 <= minutes <= 240):
        raise HTTPException(status_code=400, detail="change_pct must be 1..30 either way and minutes 1..240")
    s = get_settings()
    uid = await db.owner_user(s.owner_phone)
    created = await db.ensure_demo_alert(uid, sym, "down" if change_pct < 0 else "up",
                                         float(max(1, min(5, int(abs(change_pct))))))
    await db.set_override(sym, change_pct, minutes)
    reset = await db.reset_demo_alerts(s.owner_phone, sym)
    results = await check_once(_twilio_client(request), force=True)
    log_event(log, "demo_alert", symbol=sym, change_pct=change_pct, alert_created=created)
    return {"ok": True, "symbol": sym, "change_pct": change_pct, "alert_created": created, "reset": reset,
            "results": results}


@router.post("/voice/ended")
async def ended(form: dict = Depends(require_twilio_form)):
    """Reached after the conversation ends: we said goodbye, the caller hung up, or it broke down."""
    call_sid = form.get("CallSid", "")
    if form.get("AccountSid") != get_settings().twilio_account_sid:
        return xml(hangup())
    await call_is_over(call_sid)
    never_connected = NOT_CONNECTED.pop(call_sid, None)
    if form.get("SessionStatus") != "failed":
        return xml(hangup())
    log.warning("conversation failed call=%s connected=%s code=%s", call_sid, never_connected is None,
                re.sub(r"\D", "", form.get("ErrorCode", ""))[:6])
    if never_connected is not None:
        return xml(relay_twiml(*never_connected, basic=True))       # once: it is not remembered again
    return xml(say_and_hangup(line("lost")))
