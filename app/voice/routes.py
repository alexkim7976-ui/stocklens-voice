"""Twilio webhooks (all signature-verified) and the week-1 admin test call."""
import asyncio
import logging
import secrets

import phonenumbers
from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from twilio.rest import Client

from app import db
from app.config import get_settings
from app.logutil import log_event, mask_phone
from app.security import require_admin, require_twilio_form
from app.voice.session import GREETINGS
from app.voice.twiml import hangup, relay_twiml, say_and_hangup

router = APIRouter()
log = logging.getLogger("voice")
DAY = 86_400


def xml(body: str) -> Response:
    return Response(content=body, media_type="application/xml")


# ---------------- inbound ----------------

@router.post("/voice/incoming")
async def incoming(form: dict = Depends(require_twilio_form)):
    s = get_settings()
    caller, call_sid = form.get("From", ""), form.get("CallSid", "")
    if form.get("AccountSid") != s.twilio_account_sid or not call_sid:
        raise HTTPException(status_code=403)
    if not (await db.rate_allow(f"inbound:caller:{caller}", s.inbound_per_caller_per_day, DAY)
            and await db.rate_allow("inbound:global", s.inbound_global_per_day, DAY)):
        log_event(log, "inbound_limited", caller=mask_phone(caller))
        return xml(say_and_hangup("The daily demo limit has been reached. Please try again tomorrow."))
    await db.register_call(call_sid, "inbound", "inbound")
    log_event(log, "inbound_call", call=call_sid, caller=mask_phone(caller))
    return xml(relay_twiml(GREETINGS["inbound"], {"mode": "inbound"}))


# ---------------- outbound (week-1 test: owner's phone only) ----------------

def _twilio_client(request: Request) -> Client:
    return request.app.state.twilio


def assert_callable(number: str) -> str:
    s = get_settings()
    try:
        num = phonenumbers.parse(number, None)
    except phonenumbers.NumberParseException:
        raise HTTPException(status_code=400, detail="invalid number")
    if not phonenumbers.is_valid_number(num) or num.country_code not in s.allowed_countries:
        raise HTTPException(status_code=403, detail="country not allowed")
    e164 = phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.E164)
    if e164 != s.owner_phone:
        raise HTTPException(status_code=403, detail="week 1: only OWNER_PHONE can be called")
    return e164


@router.post("/admin/call", dependencies=[Depends(require_admin)])
async def admin_call(request: Request, to: str | None = Body(default=None, embed=True)):
    s = get_settings()
    to_e164 = assert_callable(to or s.owner_phone)
    if not await db.rate_allow("outbound:global", s.outbound_global_per_day, DAY):
        raise HTTPException(status_code=429, detail="daily outbound limit reached")
    token = secrets.token_urlsafe(24)  # random job token; Twilio echoes it back in the answer URL
    await db.create_job(token, to_e164)
    kwargs = dict(
        to=to_e164, from_=s.twilio_number,
        url=f"{s.public_base_url}/voice/outbound-answer?job={token}",
        method="POST", time_limit=s.max_call_seconds,
        status_callback=f"{s.public_base_url}/voice/status?job={token}",
        status_callback_event=["completed"], status_callback_method="POST",
    )
    if s.machine_detection == "Enable":
        kwargs["machine_detection"] = "Enable"
    try:
        call = await asyncio.to_thread(_twilio_client(request).calls.create, **kwargs)
    except Exception as e:
        await db.set_job_state(token, "failed")
        log.warning("outbound create failed: %s", str(e)[:300])
        raise HTTPException(status_code=502, detail="twilio call failed")
    log_event(log, "outbound_created", call=call.sid, to=mask_phone(to_e164))
    return {"ok": True, "call_sid": call.sid}


@router.post("/voice/outbound-answer")
async def outbound_answer(job: str = "", form: dict = Depends(require_twilio_form)):
    s = get_settings()
    call_sid = form.get("CallSid", "")
    if form.get("AccountSid") != s.twilio_account_sid or not call_sid or not job:
        return xml(hangup())
    answered_by = form.get("AnsweredBy", "human")
    is_machine = answered_by.startswith("machine") or answered_by == "fax"
    if not await db.claim_job(job, call_sid, "machine" if is_machine else "answered"):
        log.warning("outbound answer for unknown/used job")
        return xml(hangup())
    if is_machine:
        # Never read personal or financial details to a voicemail box.
        return xml(say_and_hangup("Hello, this is StockLens Voice. Goodbye."))
    await db.register_call(call_sid, "outbound", "outbound_test", job_token=job)
    return xml(relay_twiml(GREETINGS["outbound_test"], {"mode": "outbound_test"}))


@router.post("/voice/status")
async def status(job: str = "", form: dict = Depends(require_twilio_form)):
    final = form.get("CallStatus", "")
    if job and await db.job_state(job) == "queued":   # never answered: busy / no-answer / failed
        await db.set_job_state(job, "failed")
    elif job and await db.job_state(job) == "answered" and final == "completed":
        await db.set_job_state(job, "completed")
    log_event(log, "call_status", call=form.get("CallSid", ""), status=final,
              duration=form.get("CallDuration"))
    return Response(status_code=204)


@router.post("/voice/ended")
async def ended(form: dict = Depends(require_twilio_form)):
    # Reached after ConversationRelay ends (we sent "end" or the session closed).
    return xml(hangup())
