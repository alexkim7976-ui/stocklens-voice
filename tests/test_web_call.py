"""H: call from the browser (Twilio Voice SDK). Off unless the three settings are there; tokens
are short, single-purpose and rate limited, because the page is public."""
import asyncio
import time

import jwt
import pytest
from pydantic import ValidationError

from app import db
from app.config import Settings, get_settings
from tests.conftest import ACCOUNT, post_signed

SECRET = "web-secret-0123456789-0123456789-xyz"


@pytest.fixture
def web(client, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "twilio_api_key_sid", "SK" + "1" * 32)
    monkeypatch.setattr(s, "twilio_api_key_secret", SECRET)
    monkeypatch.setattr(s, "twilio_twiml_app_sid", "AP" + "2" * 32)
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM rate_events")))
    return client


def token(client, ip="203.0.113.5"):
    return client.post("/call/token", headers={"X-Real-IP": ip})


def test_off_by_default(client):
    assert token(client).status_code == 503
    r = client.get("/call")
    assert r.status_code == 200 and "+1 (518)" not in r.text and "not switched on" in r.text


def test_the_token_can_only_call_our_app(web):
    r = token(web)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    claims = jwt.decode(r.json()["token"], SECRET, algorithms=["HS256"])
    voice = claims["grants"]["voice"]
    assert voice["outgoing"]["application_sid"] == "AP" + "2" * 32 and "incoming" not in voice
    assert claims["grants"]["identity"].startswith("web-") and claims["exp"] - time.time() <= 601
    assert claims["sub"] == ACCOUNT
    assert token(web).json()["token"] != r.json()["token"]


def test_limits_per_visitor_and_in_total(web, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "web_calls_per_visitor_per_day", 2)
    monkeypatch.setattr(s, "web_calls_per_day", 3)
    assert [token(web, "203.0.113.5").status_code for _ in range(3)] == [200, 200, 429]
    assert token(web, "203.0.113.6").status_code == 200
    assert token(web, "203.0.113.7").status_code == 429
    keys = asyncio.run(db.run(lambda c: [r["key"] for r in c.execute("SELECT key FROM rate_events")]))
    assert not any("203.0.113" in k for k in keys)                            # no addresses stored


def test_a_browser_call_is_a_guest_call_and_its_token_is_not_reusable_forever(web):
    form = {"AccountSid": ACCOUNT, "From": "client:web-abc123"}
    first = post_signed(web, "/voice/incoming", {**form, "CallSid": "CAweb1"}).text
    assert "<ConversationRelay" in first
    assert asyncio.run(db.get_call("CAweb1"))["mode"] == "inbound"
    post_signed(web, "/voice/incoming", {**form, "CallSid": "CAweb2"})
    assert "daily demo limit" in post_signed(web, "/voice/incoming", {**form, "CallSid": "CAweb3"}).text.lower()


def test_the_page_is_locked_down_and_the_sdk_is_ours(web):
    r = web.get("/call")
    csp = r.headers["content-security-policy"]
    assert "'unsafe-inline'" not in csp and "script-src 'self' 'nonce-" in csp
    assert "wss://voice-js.roaming.twilio.com" in csp and "frame-ancestors 'none'" in csp
    assert SECRET not in r.text and "simulated" in r.text
    js = web.get("/call/twilio-voice.min.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"] and len(js.content) > 100_000


def test_settings_come_together_or_not_at_all():
    base = dict(public_base_url="https://x.test", twilio_account_sid="AC1", twilio_auth_token="t",
                twilio_number="+12025550100", gemini_api_key="k", gemini_model="m", owner_phone="+12025550123",
                admin_token="a" * 32, _env_file=None)
    with pytest.raises(ValidationError):
        Settings(**base, twilio_api_key_sid="SK1")
