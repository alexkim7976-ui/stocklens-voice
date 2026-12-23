"""H: "Call me if Nvidia falls 3 percent more than the market". Written before the code."""
import asyncio
import uuid

import pytest

from app import db
from app.agent import confirm
from app.agent.tools import ToolContext, run_tool
from app.worker.alert_watcher import alert_greeting, check_once

OWNER = "+12025550123"


@pytest.fixture
def owner(client, owner_alert):
    asyncio.run(db.run(lambda c: c.execute("UPDATE alerts SET status='deleted'")))
    sid, turn = "CA" + uuid.uuid4().hex, {"n": 1}
    return ToolContext(user_id=asyncio.run(db.owner_user(OWNER)), call_sid=sid, current_turn=lambda: turn["n"],
                       can_call=True, is_owner=True, current_text=lambda: "yes"), turn


def call(c, name, **args):
    return asyncio.run(run_tool(c, name, args))


def save(c, turn, **kw):
    p = call(c, "propose_alert", symbol="NVDA", direction="down", threshold_pct=3, versus_market=True, **kw)
    turn["n"] += 1
    return p, call(c, "confirm_pending")


def test_it_is_proposed_and_saved_as_its_own_kind(owner):
    c, turn = owner
    p, r = save(c, turn)
    assert p["summary"] == "Call you when NVDA falls 3% or more below the S and P 500's move in a day"
    a = call(c, "list_alerts")["alerts"][0]
    assert (a["kind"], a["direction"], a["threshold_pct"]) == ("relative", "down", 3)
    assert call(c, "propose_alert", symbol="NVDA", direction="up", target_price_usd=999,
                versus_market=True)["error"] == "invalid_input"


def test_it_fires_on_the_gap_not_on_the_move(client, app, owner):
    c, turn = owner
    save(c, turn)
    dialed = app.state.twilio.calls.created

    def market(nvda, spy):
        asyncio.run(db.set_override("NVDA", nvda, 30))
        asyncio.run(db.set_override("SPY", spy, 30))
        asyncio.run(check_once(app.state.twilio, force=True))
    market(-5, -4)                 # everything fell: not news about Nvidia
    assert dialed == []
    market(-1, 1.5)                # small move, but against the market: gap 2.5
    assert dialed == []
    market(-1.5, 1.5)              # gap 3
    assert len(dialed) == 1
    asyncio.run(db.clear_overrides())


def test_editing_keeps_the_kind_and_words_are_clear(owner):
    c, turn = owner
    _, r = save(c, turn)
    call(c, "propose_update_alert", alert_id=r["details"]["alert_id"], threshold_pct=4)
    turn["n"] += 1
    call(c, "confirm_pending")
    a = call(c, "list_alerts")["alerts"][0]
    assert (a["kind"], a["threshold_pct"]) == ("relative", 4)
    said = confirm.describe("create_alert", '{"symbol":"NVDA","direction":"down","threshold_pct":3,"versus":"market"}', True)
    assert "below the S and P 500" in said
    g = alert_greeting({"alerts": [{"symbol": "NVDA", "kind": "relative", "direction": "down", "threshold_pct": 3,
                                    "change_pct": -1.5, "spy_change_pct": 1.5, "price": 130.0}]})
    assert "Nvidia is down 1.5 percent today" in g and "3 percent below the market" in g


def test_it_watches_again_the_next_day(owner):
    c, turn = owner
    _, r = save(c, turn)
    aid = r["details"]["alert_id"]
    asyncio.run(db.run(lambda x: x.execute("UPDATE alerts SET status='triggered', last_triggered_at=1 WHERE id=?", (aid,))))
    asyncio.run(db.rearm_alerts(1000.0, 0))
    assert asyncio.run(db.alert_status(aid))["status"] == "armed"
