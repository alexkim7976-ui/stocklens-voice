"""F3: change an alert by voice ("make my Nvidia alert 7 percent"). A write, so it follows the
alert rules: propose, the caller's yes on the very next turn, the server commits. Written before the code."""
import asyncio
import uuid

import pytest

from app import db
from app.agent import confirm
from app.agent.tools import ToolContext, run_tool, market


@pytest.fixture
def ctx(app, client):
    sid = "CA" + uuid.uuid4().hex
    uid = asyncio.run(db.guest_user(sid))
    turn = {"n": 1}
    return ToolContext(user_id=uid, call_sid=sid, current_turn=lambda: turn["n"], current_text=lambda: "yes"), turn


def call(c, name, **args):
    return asyncio.run(run_tool(c, name, args))


def make(c, turn, **alert):
    call(c, "propose_alert", **alert)
    turn["n"] += 1
    return call(c, "confirm_pending")["details"]["alert_id"]


def confirm_next(c, turn):
    turn["n"] += 1
    return call(c, "confirm_pending")


def test_change_the_percent_after_a_yes(ctx):
    c, turn = ctx
    aid = make(c, turn, symbol="NVDA", direction="down", threshold_pct=5)
    p = call(c, "propose_update_alert", alert_id=aid, threshold_pct=7)
    assert p["status"] == "awaiting_caller_confirmation"
    assert p["summary"] == "Change the NVDA alert to: NVDA falls 7% or more in a day"
    assert call(c, "list_alerts")["alerts"][0]["threshold_pct"] == 5          # not yet
    assert confirm_next(c, turn)["status"] == "committed"
    a = call(c, "list_alerts")["alerts"][0]
    assert (a["id"], a["direction"], a["threshold_pct"]) == (aid, "down", 7)


def test_change_direction_or_switch_to_a_price_level(ctx):
    c, turn = ctx
    aid = make(c, turn, symbol="NVDA", direction="down", threshold_pct=5)
    price = market.quote("NVDA").price
    call(c, "propose_update_alert", alert_id=aid, direction="up", target_price_usd=round(price + 20, 2))
    confirm_next(c, turn)
    a = call(c, "list_alerts")["alerts"][0]
    assert (a["kind"], a["direction"], a["threshold_pct"], a["target_price"]) == ("price", "up", None,
                                                                                  round(price + 20, 2))
    assert call(c, "propose_update_alert", alert_id=aid, target_price_usd=round(price - 20, 2))["error"] == \
        "already_past"


def test_bad_edits_are_refused(ctx, app, client):
    c, turn = ctx
    aid = make(c, turn, symbol="NVDA", direction="either", threshold_pct=5)
    assert call(c, "propose_update_alert", alert_id=aid)["error"] == "invalid_input"                # nothing to change
    assert call(c, "propose_update_alert", alert_id=aid, threshold_pct=0.5)["error"] == "invalid_input"
    assert call(c, "propose_update_alert", alert_id=aid, target_price_usd=500)["error"] == "invalid_input"  # either + price
    assert call(c, "propose_update_alert", alert_id=aid, threshold_pct=7, target_price_usd=500)["error"] == "invalid_input"
    other_sid = "CA" + uuid.uuid4().hex
    other = ToolContext(user_id=asyncio.run(db.guest_user(other_sid)), call_sid=other_sid,
                        current_turn=lambda: 1, current_text=lambda: "yes")
    assert call(other, "propose_update_alert", alert_id=aid, threshold_pct=7)["error"] == "not_found"


def test_an_edited_alert_watches_again(ctx):
    c, turn = ctx
    aid = make(c, turn, symbol="NVDA", direction="down", threshold_pct=5)

    def fired(conn):
        with db.tx(conn):
            conn.execute("UPDATE alerts SET status='triggered', attempts=1 WHERE id=?", (aid,))
    asyncio.run(db.run(fired))
    call(c, "propose_update_alert", alert_id=aid, threshold_pct=8)
    confirm_next(c, turn)
    st = asyncio.run(db.alert_status(aid))
    assert (st["status"], st["attempts"]) == ("armed", 0)


def test_spoken_words_for_an_edit():
    payload = '{"alert_id": 3, "symbol": "NVDA", "direction": "down", "threshold_pct": 7}'
    assert confirm.describe("update_alert", payload, True) == "Done. I'll now call you when NVDA falls 7% or more in a day."
    assert "demo" in confirm.describe("update_alert", payload, False)
    assert confirm.pending_summary("update_alert", payload) == "change the NVDA alert to NVDA falls 7% or more in a day"
