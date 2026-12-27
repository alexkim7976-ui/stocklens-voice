"""Barge-in quality settings and Twilio 'info' messages. Written before the code.

- ignoreBackchannel: "uh-huh", "yeah" while the agent talks don't cut it off.
- echoPromptFiltering: the agent's own words picked up by a speakerphone don't count as the caller.
- events="tokens-played": Twilio reports what it actually played. Its message format isn't on
  Twilio's WebSocket messages page, so the server only records that it arrived (name and size,
  never the text) until a real call shows the format."""
import asyncio
import json
import time

from app import db
from app.config import get_settings
from app.voice.twiml import relay_twiml
from tests.conftest import ACCOUNT, sign


def test_twiml_turns_on_backchannel_and_echo_filtering_and_tokens_played(client):
    t = relay_twiml("Hi", {"mode": "inbound"})
    assert 'ignoreBackchannel="true"' in t and 'echoPromptFiltering="true"' in t
    assert 'events="speaker-events tokens-played"' in t
    assert 'interruptible="any"' in t and 'interruptSensitivity="high"' in t


def test_each_setting_can_be_switched_off(client, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "ignore_backchannel", False)
    monkeypatch.setattr(s, "echo_prompt_filtering", False)
    monkeypatch.setattr(s, "report_tokens_played", False)
    monkeypatch.setattr(s, "silence_seconds", 0)
    monkeypatch.setattr(s, "interrupt_sensitivity", "medium")
    t = relay_twiml("Hi", {"mode": "inbound"})
    assert "ignoreBackchannel" not in t and "echoPromptFiltering" not in t and "events=" not in t
    assert 'interruptSensitivity="medium"' in t


def test_bad_sensitivity_is_rejected():
    import pytest
    from pydantic import ValidationError

    from app.config import Settings
    base = dict(public_base_url="https://x.test", twilio_account_sid="AC1", twilio_auth_token="t",
                twilio_number="+12025550100", gemini_api_key="k", gemini_model="m", owner_phone="+12025550123",
                admin_token="a" * 32, _env_file=None)
    with pytest.raises(ValidationError):
        Settings(**base, interrupt_sensitivity="max")


def _call(client, sid, messages):
    asyncio.run(db.register_call(sid, "inbound", "inbound"))
    with client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})}) as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": sid, "accountSid": ACCOUNT}))
        for m in messages:
            ws.send_text(json.dumps(m))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "hello", "last": True}))
        text = ""
        while True:
            msg = ws.receive_json()
            text += msg["token"]
            if msg["last"]:
                return text


def test_info_messages_are_recorded_without_their_text_and_never_break_the_call(client, caplog):
    caplog.set_level("INFO")
    secret = "Nvidia is at 134 dollars"
    reply = _call(client, "CAinfo1", [
        {"type": "info", "name": "tokensPlayed", "value": {"text": secret}},
        {"type": "info", "name": "tokensPlayed", "value": secret},
        {"type": "info"},
        {"type": "info", "name": {"weird": 1}, "value": None},
    ])
    assert reply.strip() == "Hello there! See now."
    logged = [r.getMessage() for r in caplog.records if "relay_info" in r.getMessage()]
    assert len(logged) >= 2
    assert all(secret not in m for m in caplog.messages)


def test_info_messages_are_counted_on_the_session(client, app):
    from app.voice import ws as voice_ws
    seen = {}
    real = voice_ws.CallSession.metrics

    def spy(self):
        m = real(self)
        seen.update(m)
        return m
    voice_ws.CallSession.metrics = spy
    try:
        _call(client, "CAinfo2", [{"type": "info", "name": "tokensPlayed", "value": "x"}] * 3)
        end = time.monotonic() + 5
        while not seen and time.monotonic() < end:
            time.sleep(0.01)
    finally:
        voice_ws.CallSession.metrics = real
    assert seen.get("info_messages") == {"tokensPlayed": 3}
