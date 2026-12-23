"""H: live captions on the dashboard. Only the owner's own calls (a guest is never listened in
on), in memory only, gone when the call ends."""
import asyncio
import json


from app import db, live
from app.config import get_settings
from app.dashboard import PAGE
from tests.conftest import ACCOUNT, FakeLLM, hang_up, post_signed, sign

ADMIN = {"Authorization": "Bearer " + "a" * 32}


def connect(client, sid):
    ctx = client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})})
    ws = ctx.__enter__()
    ws.send_text(json.dumps({"type": "setup", "callSid": sid, "accountSid": ACCOUNT}))
    return ctx, ws


def reply(ws):
    out = ""
    while True:
        m = ws.receive_json()
        out += m.get("token", "")
        if m.get("last"):
            return out


def say(ws, text):
    ws.send_text(json.dumps({"type": "prompt", "voicePrompt": text, "last": True}))
    return reply(ws)


def now_live(client):
    return client.get("/admin/live", headers=ADMIN).json()["calls"]


def test_an_owner_call_is_captioned_and_then_forgotten(client, app):
    app.state.llm = FakeLLM(["Nvidia is ", "up today."])
    asyncio.run(db.register_call("CAlive0000000000000000000000cap001", "outbound", "outbound_test"))
    ctx, ws = connect(client, "CAlive0000000000000000000000cap001")
    say(ws, "How is Nvidia?")
    (call,) = now_live(client)
    assert call["id"] == "…cap001" and call["mode"] == "outbound_test"
    assert call["lines"][0]["who"] == "agent"                              # the greeting
    assert [(x["who"], x["text"].strip()) for x in call["lines"][-2:]] == \
        [("caller", "How is Nvidia?"), ("agent", "Nvidia is up today.")]
    hang_up(ws, lambda: not live.CALLS)
    ctx.__exit__(None, None, None)
    assert now_live(client) == [] and live.CALLS == {}

    def everything(c):
        names = [r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return json.dumps([[list(r) for r in c.execute(f"SELECT * FROM {n}")] for n in names], default=str)
    assert "How is Nvidia?" not in asyncio.run(db.run(everything))


def test_a_guest_is_never_captioned(client):
    post_signed(client, "/voice/incoming", {"CallSid": "CAliveguest", "AccountSid": ACCOUNT, "From": "+12025550181"})
    ctx, ws = connect(client, "CAliveguest")
    say(ws, "my private question")
    assert now_live(client) == []
    hang_up(ws)
    ctx.__exit__(None, None, None)


def test_the_pin_turns_captions_on_from_then_and_never_shows_digits(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "owner_pin", "4826")
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM rate_events")))
    post_signed(client, "/voice/incoming", {"CallSid": "CAlivepin", "AccountSid": ACCOUNT, "From": "+12025550123"})
    ctx, ws = connect(client, "CAlivepin")
    for d in "4826":
        ws.send_text(json.dumps({"type": "dtmf", "digit": d}))
    reply(ws)
    say(ws, "Hello there")
    (call,) = now_live(client)
    assert any(x["text"] == "Hello there" for x in call["lines"]) and "4826" not in json.dumps(call)
    hang_up(ws, lambda: not live.CALLS)
    ctx.__exit__(None, None, None)


def test_an_interrupted_line_is_marked_and_the_buffer_is_bounded():
    live.start("CAx", "alert", "Hi")
    live.agent("CAx", 1, "one two three")
    live.cut("CAx")
    assert live.snapshot()[0]["lines"][-1] == {"who": "agent", "text": "one two three", "cut": True}
    for i in range(500):
        live.caller("CAx", f"line {i}")
    assert len(live.snapshot()[0]["lines"]) == live.MAX_LINES
    live.end("CAx")
    live.caller("CAx", "after the end")
    assert live.CALLS == {}


def test_it_needs_the_token_and_the_page_shows_it(client):
    assert client.get("/admin/live").status_code == 401
    assert 'id="live"' in PAGE and "/admin/live" in PAGE and "never stored" in PAGE
