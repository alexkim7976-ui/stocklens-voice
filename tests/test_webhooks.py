import pytest

from app.config import Settings, get_settings
from tests.conftest import ACCOUNT, post_signed


def test_prod_cannot_skip_signature(monkeypatch):
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("SKIP_TWILIO_SIGNATURE", "true")
    with pytest.raises(Exception):
        Settings()


def test_short_admin_token_rejected(monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "short")
    with pytest.raises(Exception):
        Settings()


def test_ws_url_uses_wss():
    assert get_settings().ws_url == "wss://example.test/ws"


def test_unsigned_incoming_rejected(client):
    r = client.post("/voice/incoming", data={"CallSid": "CA1", "AccountSid": ACCOUNT})
    assert r.status_code == 403


def test_bad_signature_rejected(client):
    r = client.post("/voice/incoming", data={"CallSid": "CA1", "AccountSid": ACCOUNT},
                    headers={"X-Twilio-Signature": "nope"})
    assert r.status_code == 403


def test_wrong_account_rejected(client):
    r = post_signed(client, "/voice/incoming", {"CallSid": "CA1", "AccountSid": "AC" + "9" * 32})
    assert r.status_code == 403


def test_signed_incoming_returns_relay_twiml(client):
    r = post_signed(client, "/voice/incoming",
                    {"CallSid": "CAin1", "AccountSid": ACCOUNT, "From": "+12025550111"})
    assert r.status_code == 200
    body = r.text
    assert "<ConversationRelay" in body
    assert 'url="wss://example.test/ws"' in body
    assert '<Parameter name="mode" value="inbound"' in body
    assert 'action="https://example.test/voice/ended"' in body


def test_inbound_caller_limit(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "inbound_per_caller_per_day", 2)
    params = {"AccountSid": ACCOUNT, "From": "+12025550199"}
    for i in range(2):
        r = post_signed(client, "/voice/incoming", {**params, "CallSid": f"CAlim{i}"})
        assert "<ConversationRelay" in r.text
    r = post_signed(client, "/voice/incoming", {**params, "CallSid": "CAlim9"})
    assert "daily demo limit" in r.text.lower()
    assert "<Hangup" in r.text


def test_admin_call_requires_token(client):
    assert client.post("/admin/call", json={}).status_code == 401
    assert client.post("/admin/call", json={}, headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_admin_call_only_owner(client):
    h = {"Authorization": "Bearer " + "a" * 32}
    assert client.post("/admin/call", json={"to": "+12025550177"}, headers=h).status_code == 403
    assert client.post("/admin/call", json={"to": "+447700900123"}, headers=h).status_code == 403


def test_admin_call_creates_twilio_call(client, app):
    h = {"Authorization": "Bearer " + "a" * 32}
    r = client.post("/admin/call", json={}, headers=h)
    assert r.status_code == 200
    created = app.state.twilio.calls.created[-1]
    assert created["to"] == "+12025550123"
    assert created["url"].startswith("https://example.test/voice/outbound-answer?job=")
    assert created["time_limit"] == 300
    assert created["machine_detection"] == "Enable"


def _job_from(app):
    return app.state.twilio.calls.created[-1]["url"].split("job=")[1]


def test_outbound_answer_flow(client, app):
    h = {"Authorization": "Bearer " + "a" * 32}
    client.post("/admin/call", json={}, headers=h)
    job = _job_from(app)
    # unknown job -> hang up
    r = post_signed(client, "/voice/outbound-answer", {"CallSid": "CAo1", "AccountSid": ACCOUNT},
                    query="job=doesnotexist")
    assert "<Hangup" in r.text and "ConversationRelay" not in r.text
    # human -> relay
    r = post_signed(client, "/voice/outbound-answer",
                    {"CallSid": "CAo1", "AccountSid": ACCOUNT, "AnsweredBy": "human"}, query=f"job={job}")
    assert "<ConversationRelay" in r.text
    # the same job cannot be replayed
    r = post_signed(client, "/voice/outbound-answer",
                    {"CallSid": "CAo2", "AccountSid": ACCOUNT, "AnsweredBy": "human"}, query=f"job={job}")
    assert "ConversationRelay" not in r.text


def test_outbound_answer_machine(client, app):
    h = {"Authorization": "Bearer " + "a" * 32}
    client.post("/admin/call", json={}, headers=h)
    job = _job_from(app)
    r = post_signed(client, "/voice/outbound-answer",
                    {"CallSid": "CAm1", "AccountSid": ACCOUNT, "AnsweredBy": "machine_start"},
                    query=f"job={job}")
    assert "<Say>" in r.text and "ConversationRelay" not in r.text


def test_health(client):
    assert client.get("/livez").json() == {"ok": True}
    assert client.get("/readyz").status_code == 200
