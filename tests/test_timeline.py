"""F8: a timeline per call (when the caller spoke, when the first words went out, interruptions,
keypad), stored as numbers and labels only, never the words. Shown on the dashboard. Written
before the code."""
import asyncio
import json

from app import db
from app.dashboard import PAGE
from app.voice.session import MAX_EVENTS
from tests.conftest import ACCOUNT, FakeLLM, hang_up, post_signed, sign

ADMIN = {"Authorization": "Bearer " + "a" * 32}


def reply(ws):
    text = ""
    while True:
        msg = ws.receive_json()
        text += msg.get("token", "")
        if msg.get("last"):
            return text


def a_call(client, app, sid):
    post_signed(client, "/voice/incoming", {"CallSid": sid, "AccountSid": ACCOUNT, "From": "+12025550141"})
    app.state.llm = FakeLLM(["Nvidia is ", "up a bit today. ", "Anything else?"], delay=0.05)
    ctx = client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})})
    ws = ctx.__enter__()
    ws.send_text(json.dumps({"type": "setup", "callSid": sid, "accountSid": ACCOUNT}))
    ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "how is my secret stock Nvidia", "last": True}))
    reply(ws)
    ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "Nvidia is"}))
    ws.send_text(json.dumps({"type": "dtmf", "digit": "2"}))
    reply(ws)
    hang_up(ws, lambda: asyncio.run(db.call_events(sid)))
    ctx.__exit__(None, None, None)


def test_timeline_is_stored_without_words(client, app):
    a_call(client, app, "CAtime00000000000000000000abc123")
    r = client.get("/admin/calls/abc123/timeline", headers=ADMIN)
    assert r.status_code == 200
    body = r.json()
    kinds = [e["kind"] for e in body["events"]]
    for k in ("connected", "caller_spoke", "first_words", "reply_done", "interrupt", "keypad", "ended"):
        assert k in kinds, kinds
    t = [e["t_ms"] for e in body["events"]]
    assert t == sorted(t) and t[0] >= 0
    spoke = next(e for e in body["events"] if e["kind"] == "caller_spoke")
    assert spoke["detail"] == {"words": 6, "turn": 1}
    assert next(e for e in body["events"] if e["kind"] == "keypad")["detail"] == {"answer": "no"}
    assert "secret" not in json.dumps(body) and body["id"] == "…abc123"


def test_timeline_needs_admin_and_a_clean_id(client):
    assert client.get("/admin/calls/abc123/timeline").status_code == 401
    assert client.get("/admin/calls/ab%25/timeline", headers=ADMIN).status_code == 400
    assert client.get("/admin/calls/zzzzzz/timeline", headers=ADMIN).status_code == 404


def test_pin_digits_never_reach_the_timeline():
    from app.voice.session import CallSession
    s = CallSession(ws=None, call_sid="CAx", mode="inbound", llm=FakeLLM())
    s.event("pin", result="wrong")
    assert s.events[-1]["detail"] == {"result": "wrong"}
    for _ in range(MAX_EVENTS + 50):
        s.event("caller_spoke", words=1)
    assert len(s.events) == MAX_EVENTS


def test_dashboard_shows_a_timeline():
    assert 'id="timeline"' in PAGE and "/timeline" in PAGE
