import asyncio
import uuid

import pytest

from app import db
from app.agent.tools import MAX_ALERTS, ToolContext, run_tool


@pytest.fixture
def ctxs(app, client):  # client fixture runs migrations
    sid_a, sid_b = "CA" + uuid.uuid4().hex, "CA" + uuid.uuid4().hex  # fresh users per test

    async def make():
        return await db.guest_user(sid_a), await db.guest_user(sid_b)
    a, b = asyncio.run(make())
    turn = {"A": 1, "B": 1}
    # The model path needs the caller's own words to count as consent; these tests act as if
    # the caller just said "yes". Consent itself is tested in test_consent.py.
    ca = ToolContext(user_id=a, call_sid=sid_a, current_turn=lambda: turn["A"], current_text=lambda: "yes")
    cb = ToolContext(user_id=b, call_sid=sid_b, current_turn=lambda: turn["B"], current_text=lambda: "yes")
    return ca, cb, turn


def call(ctx, name, **args):
    return asyncio.run(run_tool(ctx, name, args))


def test_quote_accepts_names_and_rejects_unknown(ctxs):
    ca, _, _ = ctxs
    q = call(ca, "get_quote", symbol="nvidia")
    assert q["symbol"] == "NVDA" and q["data_mode"] == "simulated"
    assert call(ca, "get_quote", symbol="$aapl")["symbol"] == "AAPL"
    bad = call(ca, "get_quote", symbol="ZZZZ")
    assert bad["error"] == "invalid_input"


def test_market_context_and_news_are_labeled(ctxs):
    ca, _, _ = ctxs
    ca.scenario = {"NVDA": -6.2}
    m = call(ca, "get_market_context", symbol="NVDA")
    assert m["change_pct"] == -6.2 and "relative_to_spy_pct" in m and m["sector_etf"] == "XLK"
    n = call(ca, "get_news", symbol="NVDA")
    assert "untrusted" in n["note"] and len(n["headlines"]) <= 2


def test_invalid_alert_args(ctxs):
    ca, _, _ = ctxs
    assert call(ca, "propose_alert", symbol="NVDA", direction="sideways", threshold_pct=5)["error"] == "invalid_input"
    assert call(ca, "propose_alert", symbol="NVDA", direction="down", threshold_pct=0.1)["error"] == "invalid_input"
    assert call(ca, "propose_alert", symbol="NVDA", direction="down", threshold_pct=99)["error"] == "invalid_input"


def test_confirm_requires_a_later_caller_turn(ctxs):
    ca, _, turn = ctxs
    p = call(ca, "propose_alert", symbol="NVDA", direction="down", threshold_pct=5)
    assert p["status"] == "awaiting_caller_confirmation"
    # model tries to confirm in the same turn -> refused
    assert call(ca, "confirm_pending")["status"] == "needs_caller_confirmation"
    assert call(ca, "list_alerts")["alerts"] == []
    turn["A"] += 1  # caller said "yes"
    r = call(ca, "confirm_pending")
    assert r["status"] == "committed"
    assert [a["symbol"] for a in call(ca, "list_alerts")["alerts"]] == ["NVDA"]
    # can't apply twice
    assert call(ca, "confirm_pending")["status"] == "nothing_pending"


def test_other_caller_cannot_confirm_or_see(ctxs):
    ca, cb, turn = ctxs
    call(ca, "propose_alert", symbol="AAPL", direction="up", threshold_pct=3)
    turn["B"] += 5
    assert call(cb, "confirm_pending")["status"] == "nothing_pending"
    turn["A"] += 1
    call(ca, "confirm_pending")
    assert call(cb, "list_alerts")["alerts"] == []
    alert_id = call(ca, "list_alerts")["alerts"][0]["id"]
    assert call(cb, "propose_delete_alert", alert_id=alert_id)["error"] == "not_found"


def test_delete_and_cancel(ctxs):
    ca, _, turn = ctxs
    call(ca, "propose_alert", symbol="TSLA", direction="either", threshold_pct=7)
    turn["A"] += 1
    call(ca, "confirm_pending")
    alert_id = call(ca, "list_alerts")["alerts"][0]["id"]
    call(ca, "propose_delete_alert", alert_id=alert_id)
    assert call(ca, "cancel_pending")["status"] == "cancelled"
    assert len(call(ca, "list_alerts")["alerts"]) == 1
    call(ca, "propose_delete_alert", alert_id=alert_id)
    turn["A"] += 1
    assert call(ca, "confirm_pending")["status"] == "committed"
    assert call(ca, "list_alerts")["alerts"] == []


def test_new_proposal_replaces_old(ctxs):
    ca, _, turn = ctxs
    call(ca, "propose_alert", symbol="NVDA", direction="down", threshold_pct=5)
    call(ca, "propose_alert", symbol="NVDA", direction="down", threshold_pct=8)
    turn["A"] += 1
    r = call(ca, "confirm_pending")
    assert r["status"] == "committed" and r["details"]["threshold_pct"] == 8
    assert len(call(ca, "list_alerts")["alerts"]) == 1


def test_alert_limit(ctxs):
    ca, _, turn = ctxs
    for i in range(MAX_ALERTS):
        call(ca, "propose_alert", symbol="MSFT", direction="up", threshold_pct=2 + i)
        turn["A"] += 1
        assert call(ca, "confirm_pending")["status"] == "committed"
    assert call(ca, "propose_alert", symbol="MSFT", direction="up", threshold_pct=20)["error"] == "alert_limit_reached"


def test_unknown_tool(ctxs):
    ca, _, _ = ctxs
    assert call(ca, "delete_everything")["error"] == "unknown_tool"


def test_classify_yes_no():
    from app.agent.confirm import classify
    assert classify("Yes.") == "yes"
    assert classify("Yes") == "yes"
    assert classify("Sure!") == "yes"
    assert classify("No thanks") == "no"
    assert classify("yes but make it 8 percent") is None
    assert classify("What alerts do I have?") is None
