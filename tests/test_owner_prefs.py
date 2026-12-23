"""G5: the owner's saved preferences — short replies and a default stock. Narrow on purpose:
two fields, confirm-before-write, applied only to the owner's calls. Written before the code."""
import asyncio
import json
import uuid

import pytest

from app import db
from app.agent.tools import ToolContext, run_tool
from app.config import get_settings
from tests.conftest import ACCOUNT, post_signed, sign

OWNER = "+12025550123"
PIN = "4826"


@pytest.fixture
def owner(client, owner_alert):
    uid = asyncio.run(db.owner_user(OWNER))

    def clean(conn):
        with db.tx(conn):
            conn.execute("DELETE FROM owner_prefs")
    asyncio.run(db.run(clean))
    sid = "CApref" + uuid.uuid4().hex[:8]
    turn = {"n": 1}
    yield ToolContext(user_id=uid, call_sid=sid, current_turn=lambda: turn["n"], can_call=True, is_owner=True,
                      current_text=lambda: "yes"), turn, uid
    asyncio.run(db.run(clean))


def call(c, name, **args):
    return asyncio.run(run_tool(c, name, args))


def agree(c, turn):
    turn["n"] += 1
    return call(c, "confirm_pending")


def test_preferences_need_a_yes_and_merge(owner):
    c, turn, uid = owner
    p = call(c, "propose_set_preference", brevity="brief", favorite_symbol="tesla")
    assert "short" in p["summary"].lower() and "TSLA" in p["summary"]
    assert asyncio.run(db.get_pref(uid)) is None                         # not before the yes
    agree(c, turn)
    assert asyncio.run(db.get_pref(uid)) == {"brevity": "brief", "favorite": "TSLA"}
    call(c, "propose_set_preference", favorite_symbol="NVDA")            # change one field only
    agree(c, turn)
    assert asyncio.run(db.get_pref(uid)) == {"brevity": "brief", "favorite": "NVDA"}


def test_preference_input_is_checked(owner, client):
    c, _, _ = owner
    assert call(c, "propose_set_preference")["error"] == "invalid_input"
    assert call(c, "propose_set_preference", brevity="verbose")["error"] == "invalid_input"
    assert call(c, "propose_set_preference", favorite_symbol="SPY")["error"] == "invalid_input"
    sid = "CA" + uuid.uuid4().hex
    guest = ToolContext(user_id=asyncio.run(db.guest_user(sid)), call_sid=sid, current_turn=lambda: 1,
                        current_text=lambda: "yes")
    assert call(guest, "propose_set_preference", brevity="brief")["error"] == "owner_only"


class SystemGrab:
    def __init__(self):
        self.systems = []

    async def stream(self, system, history, run_tool=None):
        self.systems.append(system)
        yield "Okay."


def reply(ws):
    text = ""
    while True:
        msg = ws.receive_json()
        text += msg.get("token", "")
        if msg.get("last"):
            return text


def test_the_pin_call_welcomes_back_and_keeps_replies_short(owner, app, client, monkeypatch):
    c, turn, uid = owner
    call(c, "propose_set_preference", brevity="brief", favorite_symbol="TSLA")
    agree(c, turn)
    monkeypatch.setattr(get_settings(), "owner_pin", PIN)
    grab = SystemGrab()
    app.state.llm = grab
    post_signed(client, "/voice/incoming", {"CallSid": "CAprefpin", "AccountSid": ACCOUNT, "From": OWNER})
    with client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})}) as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": "CAprefpin", "accountSid": ACCOUNT}))
        for d in PIN:
            ws.send_text(json.dumps({"type": "dtmf", "digit": d}))
        a = reply(ws)
        assert a.startswith("PIN accepted") and "Welcome back" in a
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "How is it doing?", "last": True}))
        reply(ws)
    assert any("one short sentence" in s for s in grab.systems)
    assert "TSLA" in grab.systems[-1]                                    # the default stock was prefetched
