"""G9: the owner can arm the stage demo by voice: "Run the Nvidia demo" sets the simulated move,
arms the alert, and the watcher calls back after they hang up. Confirm-before-write, owner only.
Written before the code."""
import asyncio
import uuid

import pytest

from app import db
from app.agent.tools import ToolContext, run_tool

ADMIN = {"Authorization": "Bearer " + "a" * 32}
OWNER = "+12025550123"


@pytest.fixture
def owner(client, owner_alert):
    uid = asyncio.run(db.owner_user(OWNER))
    sid = "CAdemo" + uuid.uuid4().hex[:8]
    turn = {"n": 1}
    return ToolContext(user_id=uid, call_sid=sid, current_turn=lambda: turn["n"], can_call=True, is_owner=True,
                       current_text=lambda: "yes"), turn, owner_alert


def call(c, name, **args):
    return asyncio.run(run_tool(c, name, args))


def test_the_demo_is_armed_only_after_a_yes(owner, app, client):
    c, turn, aid = owner
    p = call(c, "propose_run_demo", symbol="nvidia", change_pct=-6.2)
    assert "hang up" in p["summary"].lower()
    assert asyncio.run(db.active_overrides()) == {}                      # nothing before the yes
    turn["n"] += 1
    r = call(c, "confirm_pending")
    assert r["status"] == "committed"
    assert asyncio.run(db.active_overrides()) == {"NVDA": -6.2}
    assert asyncio.run(db.alert_status(aid))["status"] == "armed"
    before = len(app.state.twilio.calls.created)
    client.post("/admin/alerts/check-now?force=true", headers=ADMIN)     # the background watcher's pass
    assert len(app.state.twilio.calls.created) == before + 1


def test_a_fired_alert_is_rearmed_for_the_demo(owner):
    c, turn, aid = owner

    def fired(conn):
        with db.tx(conn):
            conn.execute("UPDATE alerts SET status='triggered', attempts=1 WHERE id=?", (aid,))
    asyncio.run(db.run(fired))
    call(c, "propose_run_demo", symbol="NVDA", change_pct=-6.2)
    turn["n"] += 1
    call(c, "confirm_pending")
    st = asyncio.run(db.alert_status(aid))
    assert (st["status"], st["attempts"]) == ("armed", 0)


def test_demo_input_and_owner_gate(owner, client):
    c, _, _ = owner
    assert call(c, "propose_run_demo", symbol="SPY")["error"] == "invalid_input"
    assert call(c, "propose_run_demo", symbol="NVDA", change_pct=0.5)["error"] == "invalid_input"
    assert call(c, "propose_run_demo", symbol="NVDA", change_pct=-31)["error"] == "invalid_input"
    sid = "CA" + uuid.uuid4().hex
    guest = ToolContext(user_id=asyncio.run(db.guest_user(sid)), call_sid=sid, current_turn=lambda: 1,
                        current_text=lambda: "yes")
    assert call(guest, "propose_run_demo", symbol="NVDA")["error"] == "owner_only"


# ---------- it has to actually ring ----------

def arm(c, turn, **kw):
    r = call(c, "propose_run_demo", **{"symbol": "NVDA", "change_pct": -6.2, **kw})
    if "error" in r:
        return r
    turn["n"] += 1
    return call(c, "confirm_pending")


def watch(app, now=None, force=False):
    from app.worker.alert_watcher import check_once
    return asyncio.run(check_once(app.state.twilio, force=force, now=now))


def test_no_call_is_placed_while_the_owner_is_on_the_line(owner, app, monkeypatch):
    from app.worker import alert_watcher
    c, turn, aid = owner
    arm(c, turn)
    monkeypatch.setattr(alert_watcher, "in_quiet_hours", lambda *a: False)
    alert_watcher.OWNER_ON_LINE.add("CAlive")
    try:
        assert watch(app) == [{"skipped": "owner_on_call"}]
        assert app.state.twilio.calls.created == []
        assert asyncio.run(db.alert_status(aid))["status"] == "armed"    # not burned as a missed call
    finally:
        alert_watcher.OWNER_ON_LINE.discard("CAlive")
    watch(app)
    assert len(app.state.twilio.calls.created) == 1                     # rings after the hang-up


def test_the_requested_demo_rings_in_quiet_hours_but_nothing_else_does(owner, app, monkeypatch):
    from app.worker import alert_watcher
    c, turn, aid = owner
    monkeypatch.setattr(alert_watcher, "in_quiet_hours", lambda *a: True)
    asyncio.run(db.set_override("NVDA", -6.2, 30))
    watch(app)
    assert app.state.twilio.calls.created == []                         # an ordinary alert waits
    arm(c, turn)
    watch(app)
    assert len(app.state.twilio.calls.created) == 1                     # the owner asked for this one
    asyncio.run(db.finish_alert_call([aid], False, 2, 0))               # not answered
    watch(app)
    assert len(app.state.twilio.calls.created) == 1                     # the exception is one call only


def test_an_alert_that_would_not_fire_gets_a_matching_one(owner, app, client):
    c, turn, aid = owner                                                # NVDA down 5%
    assert arm(c, turn, change_pct=6.0)["details"]["alert_created"] is True
    client.post("/admin/alerts/check-now?force=true", headers=ADMIN)
    assert len(app.state.twilio.calls.created) == 1


def test_no_demo_while_calls_are_paused(owner):
    c, turn, _ = owner
    call(c, "propose_pause_alerts", action="pause")
    turn["n"] += 1
    call(c, "confirm_pending")
    try:
        assert call(c, "propose_run_demo", symbol="NVDA")["error"] == "calls_paused"
    finally:
        call(c, "propose_pause_alerts", action="resume")
        turn["n"] += 1
        call(c, "confirm_pending")


def test_the_websocket_marks_the_owner_as_on_the_line(client, app):
    import json
    from app.worker.alert_watcher import OWNER_ON_LINE
    from tests.conftest import ACCOUNT, hang_up, sign
    asyncio.run(db.register_call("CAonline", "outbound", "outbound_test"))
    asyncio.run(db.register_call("CAguestline", "inbound", "inbound"))
    for sid, on in (("CAonline", True), ("CAguestline", False)):
        with client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})}) as ws:
            ws.send_text(json.dumps({"type": "setup", "callSid": sid, "accountSid": ACCOUNT}))
            ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "Hello", "last": True}))
            while not ws.receive_json().get("last"):
                pass
            assert (sid in OWNER_ON_LINE) is on
            hang_up(ws, lambda: sid not in OWNER_ON_LINE)
        assert sid not in OWNER_ON_LINE
