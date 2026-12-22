"""F7: after an owner call, a short summary email through Twilio SendGrid. Off unless the key and
both addresses are set. It never contains what the caller said. Written before the code."""
import asyncio
import json

import httpx
import pytest

from app import mailer
from app.config import get_settings
from tests.conftest import ACCOUNT, hang_up, post_signed, sign

ADMIN = {"Authorization": "Bearer " + "a" * 32}


@pytest.fixture
def email_on(monkeypatch, client):
    s = get_settings()
    monkeypatch.setattr(s, "sendgrid_api_key", "SG.test-key")
    monkeypatch.setattr(s, "summary_email_to", "owner@example.com")
    monkeypatch.setattr(s, "summary_email_from", "bot@example.com")
    sent = []

    async def fake_send(to, subject, text):
        sent.append({"to": to, "subject": subject, "text": text})
        return True
    monkeypatch.setattr(mailer, "send_email", fake_send)
    return sent


def test_off_unless_configured(client):
    assert mailer.enabled() is False


def test_summary_text_has_facts_not_words():
    text = mailer.summary_text({"mode": "alert", "seconds": 95, "turns": 3, "interrupts": 1, "p50": 1400.0,
                                "symbols": ["NVDA", "AMD"],
                                "changes": ["Saved an alert: NVDA falls 7% or more in a day"]})
    assert "Alert call" in text and "1 m 35 s" in text and "NVDA, AMD" in text
    assert "Saved an alert: NVDA falls 7% or more in a day" in text and "simulated" in text
    assert "not investment advice" in text


def test_sendgrid_request():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(202)
    ok = asyncio.run(mailer.post_sendgrid("SG.k", "bot@example.com", "owner@example.com", "Subj", "Body",
                                          transport=httpx.MockTransport(handler)))
    assert ok is True and seen["auth"] == "Bearer SG.k"
    assert seen["body"]["personalizations"][0]["to"] == [{"email": "owner@example.com"}]
    assert seen["body"]["from"] == {"email": "bot@example.com"} and seen["body"]["subject"] == "Subj"
    bad = asyncio.run(mailer.post_sendgrid("SG.k", "a@x.com", "b@x.com", "s", "t",
                                           transport=httpx.MockTransport(lambda r: httpx.Response(401))))
    assert bad is False


def reply(ws):
    text = ""
    while True:
        msg = ws.receive_json()
        text += msg.get("token", "")
        if msg.get("last"):
            return text


def run_call(client, sid, mode_setup, done=lambda: False):
    mode_setup()
    ctx = client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})})
    ws = ctx.__enter__()
    ws.send_text(json.dumps({"type": "setup", "callSid": sid, "accountSid": ACCOUNT}))
    ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "my secret plan about Nvidia", "last": True}))
    reply(ws)
    hang_up(ws, done, 1.0)
    ctx.__exit__(None, None, None)


def test_an_owner_call_sends_one_email(email_on, client, app):
    from app import db
    run_call(client, "CAmail1", lambda: asyncio.run(db.register_call("CAmail1", "outbound", "outbound_test")),
             lambda: bool(email_on))
    assert len(email_on) == 1
    mail = email_on[0]
    assert mail["to"] == "owner@example.com" and mail["subject"] == "StockLens Voice call summary"
    assert "secret plan" not in mail["text"] and "NVDA" in mail["text"]


def test_a_guest_call_sends_nothing(email_on, client, app):
    post_signed(client, "/voice/incoming", {"CallSid": "CAmail2", "AccountSid": ACCOUNT, "From": "+12025550142"})
    run_call(client, "CAmail2", lambda: None)
    assert email_on == []


def test_config_shows_email_without_the_key(email_on, client):
    body = client.get("/admin/config", headers=ADMIN).json()
    assert body["email_summary"] == {"enabled": True, "to": "o•••@example.com"}
    assert "SG.test-key" not in json.dumps(body)
