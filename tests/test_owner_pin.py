"""Owner recognition with a keypad PIN. Written before the code.

Caller ID can be spoofed, so a call from OWNER_PHONE is only a hint: the caller must type
OWNER_PIN before the call acts as the owner (owner's alerts, alert calls to the owner's phone).
- Off unless OWNER_PIN is set (4-8 digits); then a call from OWNER_PHONE is offered the PIN.
- The PIN is read only before the caller's first spoken words. After that, keys are 1 = yes,
  2 = no as before. '#' submits early, '*' clears.
- 3 wrong PINs close PIN entry for the call; 5 wrong PINs in a day lock it for the day.
- PIN digits are never logged."""
import asyncio
import json

import pytest
from pydantic import ValidationError

from app import db
from app.config import Settings, get_settings
from tests.conftest import ACCOUNT, post_signed, sign

OWNER = "+12025550123"
PIN = "4826"


@pytest.fixture
def pin_on(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "owner_pin", PIN)

    def q(conn):
        with db.tx(conn):
            conn.execute("DELETE FROM rate_events")
            conn.execute("UPDATE alerts SET status='deleted'")
    asyncio.run(db.run(q))
    return client


def base_settings(**kw):
    return dict(public_base_url="https://x.test", twilio_account_sid="AC1", twilio_auth_token="t",
                twilio_number="+12025550100", gemini_api_key="k", gemini_model="m", owner_phone=OWNER,
                admin_token="a" * 32, _env_file=None, **kw)


def test_pin_must_be_4_to_8_digits():
    Settings(**base_settings(owner_pin="0042"))
    assert Settings(**base_settings()).owner_pin == ""
    for bad in ("123", "123456789", "12a4", "12 34"):
        with pytest.raises(ValidationError):
            Settings(**base_settings(owner_pin=bad))


def incoming(client, sid, caller):
    return post_signed(client, "/voice/incoming", {"CallSid": sid, "AccountSid": ACCOUNT, "From": caller}).text


def test_owner_number_is_offered_the_pin(pin_on):
    twiml = incoming(pin_on, "CApin0", OWNER)
    assert "PIN" in twiml and 'value="owner_inbound"' in twiml
    assert asyncio.run(db.get_call("CApin0"))["mode"] == "owner_inbound"


def test_other_numbers_and_no_pin_configured_stay_guests(pin_on, monkeypatch):
    assert "PIN" not in incoming(pin_on, "CApin1", "+12025550199")
    assert asyncio.run(db.get_call("CApin1"))["mode"] == "inbound"
    monkeypatch.setattr(get_settings(), "owner_pin", "")
    assert "PIN" not in incoming(pin_on, "CApin2", OWNER)
    assert asyncio.run(db.get_call("CApin2"))["mode"] == "inbound"


class Proposer:
    async def stream(self, system, history, run_tool=None):
        text = history[-1].text.lower()
        if "alert me" in text:
            r = await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
            yield r.get("summary", "no") + ". Should I save that?"
        else:
            yield "Okay."


def reply(ws):
    text = ""
    while True:
        msg = ws.receive_json()
        text += msg.get("token", "")
        if msg.get("last"):
            return text


def connect(client, sid):
    ws_ctx = client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})})
    ws = ws_ctx.__enter__()
    ws.send_text(json.dumps({"type": "setup", "callSid": sid, "accountSid": ACCOUNT}))
    return ws_ctx, ws


def keys(ws, digits):
    for d in digits:
        ws.send_text(json.dumps({"type": "dtmf", "digit": d}))


def say(ws, text):
    ws.send_text(json.dumps({"type": "prompt", "voicePrompt": text, "last": True}))
    return reply(ws)


def test_right_pin_makes_the_call_the_owners(pin_on, app):
    app.state.llm = Proposer()
    incoming(pin_on, "CApin3", OWNER)
    ctx, ws = connect(pin_on, "CApin3")
    try:
        keys(ws, PIN)
        assert reply(ws).startswith("PIN accepted")
        assert "Call you when Nvidia falls 5 percent" in say(ws, "Alert me if Nvidia drops 5 percent")
        assert say(ws, "Yes").startswith("Done. I'll call you when Nvidia falls 5 percent")
    finally:
        ctx.__exit__(None, None, None)
    watched = asyncio.run(db.alerts_to_watch())
    assert [(a["symbol"], a["phone"]) for a in watched] == [("NVDA", OWNER)]


def test_hash_submits_and_star_clears(pin_on, app):
    app.state.llm = Proposer()
    incoming(pin_on, "CApin4", OWNER)
    ctx, ws = connect(pin_on, "CApin4")
    try:
        keys(ws, "99*" + PIN)
        assert reply(ws).startswith("PIN accepted")
    finally:
        ctx.__exit__(None, None, None)
    incoming(pin_on, "CApin5", OWNER)
    ctx, ws = connect(pin_on, "CApin5")
    try:
        keys(ws, "12#")
        assert "didn't match" in reply(ws)
    finally:
        ctx.__exit__(None, None, None)


def test_wrong_pin_stays_guest_and_three_wrong_close_pin_entry(pin_on, app):
    app.state.llm = Proposer()
    incoming(pin_on, "CApin6", OWNER)
    ctx, ws = connect(pin_on, "CApin6")
    try:
        keys(ws, "1111")
        assert "didn't match" in reply(ws)
        keys(ws, "2222")
        assert "didn't match" in reply(ws)
        keys(ws, "3333")
        assert "closed for this call" in reply(ws)
        keys(ws, PIN)                                    # too late: these keys mean nothing now
        assert "public demo" in say(ws, "Alert me if Nvidia drops 5 percent")   # still a guest
    finally:
        ctx.__exit__(None, None, None)
    assert asyncio.run(db.alerts_to_watch()) == []


def test_five_wrong_pins_in_a_day_lock_it_even_for_the_right_one(pin_on, app):
    app.state.llm = Proposer()
    for i, wrong in enumerate(("0000", "0001", "0002", "0003", "0004")):
        incoming(pin_on, f"CAlock{i}", OWNER)
        ctx, ws = connect(pin_on, f"CAlock{i}")
        try:
            keys(ws, wrong)
            reply(ws)
        finally:
            ctx.__exit__(None, None, None)
    incoming(pin_on, "CAlock9", OWNER)
    ctx, ws = connect(pin_on, "CAlock9")
    try:
        keys(ws, PIN)
        assert "locked for today" in reply(ws)
    finally:
        ctx.__exit__(None, None, None)


def test_after_the_first_spoken_words_keys_are_yes_and_no_again(pin_on, app):
    app.state.llm = Proposer()
    incoming(pin_on, "CApin7", OWNER)
    ctx, ws = connect(pin_on, "CApin7")
    try:
        assert "Should I save that?" in say(ws, "Alert me if Nvidia drops 5 percent")
        keys(ws, "1")
        assert reply(ws).startswith("Done, saved")       # guest wording: it was consent, not a PIN digit
    finally:
        ctx.__exit__(None, None, None)


def test_a_guest_number_never_gets_pin_entry(pin_on, app):
    app.state.llm = Proposer()
    incoming(pin_on, "CApin8", "+12025550188")
    ctx, ws = connect(pin_on, "CApin8")
    try:
        keys(ws, PIN)                                    # no PIN mode: 4,8,2,6 are not 1 or 2, so ignored
        assert "public demo" in say(ws, "Alert me if Nvidia drops 5 percent")
    finally:
        ctx.__exit__(None, None, None)


def test_pin_digits_are_never_logged(pin_on, app, caplog):
    caplog.set_level("DEBUG")
    app.state.llm = Proposer()
    incoming(pin_on, "CApin9", OWNER)
    ctx, ws = connect(pin_on, "CApin9")
    try:
        keys(ws, PIN)
        reply(ws)
    finally:
        ctx.__exit__(None, None, None)
    assert all(PIN not in m for m in caplog.messages)
