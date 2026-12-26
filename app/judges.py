"""Checking the judges' code, for the conversation and for the keypad door that stays open when
the public demo is used up.

Wrong codes are counted per phone. A count shared by everyone would let one stranger lock every
judge out; guessing across many phones is bounded by the daily call and door limits instead, and
the code opens nothing but a tour that still needs the caller's own verified phone."""
import hmac

from app import db
from app.config import get_settings
from app.privacy import PhoneNumber

DAY = 86_400
FAILS_PER_PHONE_PER_DAY = 5


async def check_code(caller: PhoneNumber, typed: str) -> str:
    """"ok", "wrong" or "locked". The code is never logged; the comparison is constant-time."""
    code, key = get_settings().judge_code, caller.rate_key("judge:fail")
    if not code or not await db.rate_allow(key, FAILS_PER_PHONE_PER_DAY, DAY):
        return "locked"
    if hmac.compare_digest(typed.encode(), code.encode()):
        await db.rate_refund(key)
        return "ok"
    return "wrong"
