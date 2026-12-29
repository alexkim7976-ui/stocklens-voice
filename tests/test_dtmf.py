"""Keypad (DTMF) consent: 1 = yes, 2 = no. Written before the code.

A key press is the caller's answer for that turn, so every consent rule that protects a
spoken "yes" protects a pressed 1 too: it must be the very next turn after the proposal,
the read-back must not have been cut off, and with nothing waiting it saves nothing."""
import asyncio
import json

from app import db
from app.agent.prompt import SYSTEM_PROMPT
from app.voice.session import CallSession
from app.voice.twiml import relay_twiml
from tests.conftest import ACCOUNT, sign


class Proposer:
    """Proposes an NVDA alert whenever the caller says 'alert', otherwise small talk."""

    def __init__(self):
        self.heard = []

    async def stream(self, system, history, run_tool=None):
        text = history[-1].text
        self.heard.append(text)
        if "alert me" in text.lower():
            await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
            yield "I can save an alert for when Nvidia falls 5 percent. Should I save that?"
        else:
            yield "Okay."


class Sock:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


async def _session(call_sid, llm):
    uid = await db.guest_user(call_sid)
    s = CallSession(Sock(), call_sid, "inbound", llm, user_id=uid)
    return s, uid, asyncio.create_task(s.writer())


async def _turn(s, text):
    await s.on_prompt(text)
    await s.task


async def _press(s, digit):
    task_before = s.task
    await s.on_dtmf(digit)
    if s.task is not None and s.task is not task_before:
        await s.task


def _run(coro):
    return asyncio.run(coro)


def test_twiml_turns_on_keypad_detection(client):
    assert 'dtmfDetection="true"' in relay_twiml("Hi", {"mode": "inbound"})


def test_prompt_tells_the_model_to_offer_the_keypad():
    assert "press 1" in SYSTEM_PROMPT and "2 to cancel" in SYSTEM_PROMPT


def test_pressing_1_saves_the_pending_alert_without_the_model(client):
    async def go():
        llm = Proposer()
        s, uid, w = await _session("CAdtmf1", llm)
        await _turn(s, "Alert me if Nvidia drops 5 percent")
        await _press(s, "1")
        w.cancel()
        return s, llm, await db.list_alerts(uid)

    s, llm, alerts = _run(go())
    assert [a["symbol"] for a in alerts] == ["NVDA"]
    assert s.history[-1].text.startswith("Done, saved for when Nvidia falls 5 percent")
    assert len(llm.heard) == 1                      # the server applied it; the model wasn't asked


def test_pressing_2_cancels_the_pending_alert(client):
    async def go():
        s, uid, w = await _session("CAdtmf2", Proposer())
        await _turn(s, "Alert me if Nvidia drops 5 percent")
        await _press(s, "2")
        pending = await db.pending_operation(uid, "CAdtmf2")
        w.cancel()
        return s, pending, await db.list_alerts(uid)

    s, pending, alerts = _run(go())
    assert alerts == [] and pending is None
    assert s.history[-1].text.startswith("Okay, I won't make that change")


def test_pressing_1_with_nothing_waiting_saves_nothing(client):
    async def go():
        s, uid, w = await _session("CAdtmf3", Proposer())
        await _turn(s, "How is Nvidia?")
        await _press(s, "1")
        w.cancel()
        return await db.list_alerts(uid)

    assert _run(go()) == []


def test_pressing_1_after_cutting_off_the_readback_saves_nothing(client):
    async def go():
        s, uid, w = await _session("CAdtmf4", Proposer())
        await _turn(s, "Alert me if Nvidia drops 5 percent")
        await s.on_interrupt("I can save an")       # the caller never heard the change
        await _press(s, "1")
        w.cancel()
        return await db.list_alerts(uid)

    assert _run(go()) == []


def test_pressing_1_two_turns_later_is_not_consent(client):
    async def go():
        s, uid, w = await _session("CAdtmf5", Proposer())
        await _turn(s, "Alert me if Nvidia drops 5 percent")
        await _turn(s, "Actually, how is Apple?")
        await _press(s, "1")
        w.cancel()
        return await db.list_alerts(uid)

    assert _run(go()) == []


def test_other_keys_are_ignored_and_do_not_use_up_the_turn(client):
    async def go():
        s, uid, w = await _session("CAdtmf6", Proposer())
        await _turn(s, "Alert me if Nvidia drops 5 percent")
        turns = s.turns
        for key in ("5", "#", "*", "", "11", None):
            await _press(s, key)
        assert s.turns == turns                     # the proposal is still answerable
        await _press(s, "1")
        w.cancel()
        return await db.list_alerts(uid)

    assert [a["symbol"] for a in _run(go())] == ["NVDA"]


def test_key_press_after_the_call_is_ending_does_nothing(client):
    async def go():
        s, uid, w = await _session("CAdtmf7", Proposer())
        await _turn(s, "Alert me if Nvidia drops 5 percent")
        await s.end("time_limit")
        await _press(s, "1")
        w.cancel()
        return await db.list_alerts(uid)

    assert _run(go()) == []


def test_dtmf_message_over_the_real_websocket_saves(client, app):
    app.state.llm = Proposer()
    _run(db.register_call("CAdtmfws", "inbound", "inbound"))

    def reply(ws):
        text = ""
        while True:
            msg = ws.receive_json()
            text += msg.get("token", "")                       # the sound before "Done" has none
            if msg.get("last"):
                return text

    with client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})}) as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": "CAdtmfws", "accountSid": ACCOUNT}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "Alert me if Nvidia drops 5 percent", "last": True}))
        assert "Should I save that?" in reply(ws)
        ws.send_text(json.dumps({"type": "dtmf", "digit": "1"}))
        assert reply(ws).startswith("Done, saved for when Nvidia falls 5 percent")
