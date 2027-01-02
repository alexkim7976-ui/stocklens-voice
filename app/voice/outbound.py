"""Placing outbound calls. Used by the admin test call and by the alert watcher.

Every outbound call goes through `place_call`, so the same checks apply everywhere:
- the number must be valid, in an allowed country, and be OWNER_PHONE
  (the demo never dials numbers it hasn't verified),
- a global daily limit caps cost,
- the answer URL carries a random one-time job token, not anything guessable.
"""
import asyncio
import logging
import secrets
import time

import phonenumbers
from twilio.base.exceptions import TwilioRestException

from app import db
from app.config import get_settings
from app.logutil import log_event
from app.privacy import PhoneNumber
from app.voice import optouts

log = logging.getLogger("outbound")
DAY = 86_400


class OutboundError(Exception):
    def __init__(self, code: int, reason: str, maybe_placed: bool = False):
        super().__init__(reason)
        self.code, self.reason = code, reason
        self.maybe_placed = maybe_placed   # Twilio may have created the call; we just didn't hear back


def callable_number(number: str, verified: bool = False) -> PhoneNumber:
    """The only gate to dialing. OWNER_PHONE always; another number only when the caller checked
    that its owner verified it (db.is_verified)."""
    s = get_settings()
    try:
        num = phonenumbers.parse(number, None)
    except phonenumbers.NumberParseException:
        raise OutboundError(400, "invalid number")
    e164 = PhoneNumber(phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.E164))
    if not e164.may_be_called(s.allowed_countries):
        raise OutboundError(403, "country not allowed")
    if e164 != s.owner_phone and not verified:
        raise OutboundError(403, "only OWNER_PHONE can be called")
    return e164


async def place_call(client, to: str, mode: str, context: dict | None = None,
                     token: str | None = None, guest: bool = False, judge: bool = False) -> str:
    """Create the job (unless the caller already created it under `token`), ask Twilio
    to dial, return the call SID. Raises OutboundError."""
    s = get_settings()
    if guest:
        to_num = callable_number(to, verified=await db.is_verified(to, time.time()))
        if optouts.stopped(to_num):                            # they said stop, and it isn't even written down yet
            raise OutboundError(403, "opted out")
        per_phone, total = (("judge:out", 5), ("outbound:judges", s.judge_calls_per_day)) if judge else \
            (("guest:out", s.guest_calls_per_day), ("outbound:guests", s.guest_outbound_per_day))
        if not (await db.rate_allow(to_num.rate_key(per_phone[0]), per_phone[1], DAY)
                and await db.rate_allow(total[0], total[1], DAY)):
            raise OutboundError(429, "daily guest call limit reached")
    else:
        to_num = callable_number(to)
    if not guest and not await db.rate_allow("outbound:global", s.outbound_global_per_day, DAY):
        raise OutboundError(429, "daily outbound limit reached")
    if token is None:
        token = secrets.token_urlsafe(24)
        await db.create_job(token, to_num.e164, mode, context)
    kwargs = dict(
        to=to_num.e164, from_=s.twilio_number,
        url=f"{s.public_base_url}/voice/outbound-answer?job={token}",
        method="POST", time_limit=s.max_call_seconds,
        status_callback=f"{s.public_base_url}/voice/status?job={token}",
        status_callback_event=["completed"], status_callback_method="POST",
    )
    if s.machine_detection == "Enable":
        # In the background: otherwise Twilio holds the call in silence until it has decided, and
        # people hang up. What is private waits for the verdict (see CallSession.on_verdict).
        kwargs.update(machine_detection="Enable", async_amd="true", async_amd_status_callback_method="POST",
                      async_amd_status_callback=f"{s.public_base_url}/voice/answered-by?job={token}",
                      machine_detection_silence_timeout=3000)
    try:
        call = await asyncio.to_thread(client.calls.create, **kwargs)
    except TwilioRestException as e:
        # Twilio answered with an error: no call was created.
        await db.set_job_state(token, "failed")
        log.warning("outbound create rejected: %s", str(e)[:300])
        raise OutboundError(502, "twilio call failed")
    except Exception as e:
        # Timeout or lost connection: the call may exist. Keep the job 'queued' so that if the
        # phone rings, answering works and the status callback closes it normally.
        log.warning("outbound create outcome unknown: %s", str(e)[:300])
        await db.rate_record(to_num.rate_key("placed"))
        raise OutboundError(504, "twilio response lost; call may have been placed", maybe_placed=True)
    await db.rate_record(to_num.rate_key("placed"))            # for "did you just call me?": a code and a time, no number
    log_event(log, "outbound_created", call=call.sid, mode=mode, to=to_num.masked)
    return call.sid
