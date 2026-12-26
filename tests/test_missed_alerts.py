"""F2: an alert call nobody answered is remembered. When the owner calls in and types the PIN,
the server says what they missed first, once. Written before the code."""
import asyncio
import json
import time
import uuid

import pytest

from app import db
from app.config import get_settings
from app.worker.alert_watcher import missed_summary
from tests.conftest import ACCOUNT, post_signed, sign

ADMIN = {"Authorization": "Bearer " + "a" * 32}
OWNER = "+12025550123"
PIN = "4826"


@pytest.fixture
def pin_on(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "owner_pin", PIN)

    def q(conn):
        with db.tx(conn):
            conn.execute("DELETE FROM rate_events")
            conn.execute("DELETE FROM missed_alerts")
    asyncio.run(db.run(q))
    return client


def new_sid():
    return "CA" + uuid.uuid4().hex


def fire(client, app):
    client.post("/admin/market", json={"symbol": "NVDA", "change_pct": -6.2, "minutes": 30}, headers=ADMIN)
    client.post("/admin/alerts/check-now?force=true", headers=ADMIN)
    return app.state.twilio.calls.created[-1]["url"].split("job=")[1]


def owner_id():
    return asyncio.run(db.owner_user(OWNER))


def test_unanswered_alert_call_is_remembered(pin_on, app, owner_alert):
    job = fire(pin_on, app)
    post_signed(pin_on, "/voice/status", {"CallSid": new_sid(), "CallStatus": "no-answer"}, query=f"job={job}")
    missed = asyncio.run(db.unheard_missed(owner_id(), time.time() - 3600))
    assert [(m["symbol"], m["detail"]["change_pct"]) for m in missed] == [("NVDA", -6.2)]


def test_voicemail_counts_as_missed_but_an_answered_call_does_not(pin_on, app, owner_alert):
    job = fire(pin_on, app)
    sid = new_sid()
    post_signed(pin_on, "/voice/outbound-answer", {"CallSid": sid, "AccountSid": ACCOUNT,
                                                   "AnsweredBy": "machine_start"}, query=f"job={job}")
    post_signed(pin_on, "/voice/status", {"CallSid": sid, "CallStatus": "completed"}, query=f"job={job}")
    assert len(asyncio.run(db.unheard_missed(owner_id(), 0))) == 1

    # The retry is answered: what the owner heard on that call is no longer "missed".
    asyncio.run(db.reset_demo_alerts(OWNER, "NVDA"))
    job2 = fire(pin_on, app)
    sid2 = new_sid()
    post_signed(pin_on, "/voice/outbound-answer", {"CallSid": sid2, "AccountSid": ACCOUNT, "AnsweredBy": "human"}, query=f"job={job2}")
    post_signed(pin_on, "/voice/status", {"CallSid": sid2, "CallStatus": "completed"}, query=f"job={job2}")
    assert asyncio.run(db.unheard_missed(owner_id(), 0)) == []


def test_missed_summary_words():
    pct = {"symbol": "NVDA", "direction": "down", "threshold_pct": 5, "change_pct": -6.2, "price": 123.6}
    price = {"symbol": "AAPL", "direction": "up", "target_price": 220.0, "change_pct": 4.0, "price": 221.0}
    assert missed_summary([pct]) == ("While you were away, an alert call didn't reach you: in simulated data, "
                                     "NVDA was down 6.2%, past your 5% alert.")
    assert "AAPL was at $221.00, past your alert at $220.00" in missed_summary([pct, price])
    assert missed_summary([]) == ""


def reply(ws):
    text = ""
    while True:
        msg = ws.receive_json()
        text += msg.get("token", "")
        if msg.get("last"):
            return text


def pin_call(client, sid):
    post_signed(client, "/voice/incoming", {"CallSid": sid, "AccountSid": ACCOUNT, "From": OWNER})
    ctx = client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})})
    ws = ctx.__enter__()
    ws.send_text(json.dumps({"type": "setup", "callSid": sid, "accountSid": ACCOUNT}))
    for d in PIN:
        ws.send_text(json.dumps({"type": "dtmf", "digit": d}))
    try:
        return reply(ws)
    finally:
        ctx.__exit__(None, None, None)


def test_the_pin_call_tells_the_owner_once(pin_on, app, owner_alert):
    job = fire(pin_on, app)
    post_signed(pin_on, "/voice/status", {"CallSid": new_sid(), "CallStatus": "busy"}, query=f"job={job}")
    first = pin_call(pin_on, "CAmiss1")
    assert first.startswith("PIN accepted") and "didn't reach you" in first and "Nvidia was down 6.2 percent" in first
    second = pin_call(pin_on, "CAmiss2")
    assert second.startswith("PIN accepted") and "didn't reach you" not in second


def test_old_missed_alerts_are_not_read(pin_on, app, owner_alert):
    job = fire(pin_on, app)
    post_signed(pin_on, "/voice/status", {"CallSid": new_sid(), "CallStatus": "no-answer"}, query=f"job={job}")

    def age(conn):
        with db.tx(conn):
            conn.execute("UPDATE missed_alerts SET created_at = created_at - 2 * 86400")
    asyncio.run(db.run(age))
    assert "didn't reach you" not in pin_call(pin_on, "CAmiss3")
