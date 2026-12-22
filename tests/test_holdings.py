"""F10: demo holdings and today's simulated profit and loss. "I have 10 shares of Nvidia" is a
write (propose, yes, commit). The answer is arithmetic only, never advice. Written before the code."""
import asyncio
import uuid

import pytest

from app import db
from app.agent import confirm
from app.agent.prompt import SYSTEM_PROMPT
from app.agent.router import plan
from app.agent.tools import MAX_HOLDINGS, ToolContext, market, run_tool


@pytest.fixture
def ctx(app, client):
    sid = "CA" + uuid.uuid4().hex
    uid = asyncio.run(db.guest_user(sid))
    turn = {"n": 1}
    return ToolContext(user_id=uid, call_sid=sid, current_turn=lambda: turn["n"], current_text=lambda: "yes"), turn


def call(c, name, **args):
    return asyncio.run(run_tool(c, name, args))


def hold(c, turn, symbol, shares):
    p = call(c, "propose_holding_change", symbol=symbol, action="set", shares=shares)
    turn["n"] += 1
    return p, call(c, "confirm_pending")


def test_set_needs_a_yes_then_pnl_is_arithmetic(ctx):
    c, turn = ctx
    p = call(c, "propose_holding_change", symbol="nvidia", action="set", shares=10)
    assert p["summary"] == "Record 10 shares of NVDA in your demo holdings"
    assert call(c, "get_portfolio")["holdings"] == []
    turn["n"] += 1
    assert call(c, "confirm_pending")["status"] == "committed"
    r = call(c, "get_portfolio")
    q = market.quote("NVDA")
    h = r["holdings"][0]
    prev = q.price / (1 + q.change_pct / 100)
    assert (h["symbol"], h["shares"], h["price_usd"]) == ("NVDA", 10, q.price)
    assert h["value_usd"] == round(10 * q.price, 2) and h["pnl_today_usd"] == round(10 * (q.price - prev), 2)
    assert r["total_value_usd"] == h["value_usd"] and r["total_pnl_today_usd"] == h["pnl_today_usd"]
    assert r["data_mode"] == "simulated" and "advice" in r["note"]


def test_update_remove_and_totals(ctx):
    c, turn = ctx
    hold(c, turn, "NVDA", 10)
    hold(c, turn, "NVDA", 15)
    hold(c, turn, "AAPL", 2.5)
    r = call(c, "get_portfolio")
    assert [(h["symbol"], h["shares"]) for h in r["holdings"]] == [("NVDA", 15), ("AAPL", 2.5)]
    assert r["total_value_usd"] == round(sum(h["value_usd"] for h in r["holdings"]), 2)
    p = call(c, "propose_holding_change", symbol="NVDA", action="remove")
    assert p["summary"] == "Remove NVDA from your demo holdings"
    turn["n"] += 1
    call(c, "confirm_pending")
    assert [h["symbol"] for h in call(c, "get_portfolio")["holdings"]] == ["AAPL"]


def test_holding_input_is_checked(ctx):
    c, turn = ctx
    for bad in (0, -3, 2_000_000):
        assert call(c, "propose_holding_change", symbol="NVDA", action="set", shares=bad)["error"] == "invalid_input"
    assert call(c, "propose_holding_change", symbol="NVDA", action="set")["error"] == "invalid_input"
    assert call(c, "propose_holding_change", symbol="SPY", action="set", shares=1)["error"] == "invalid_input"
    assert call(c, "propose_holding_change", symbol="NVDA", action="remove")["error"] == "not_held"
    assert MAX_HOLDINGS == 10


def test_holdings_are_private(app, client):
    a_sid, b_sid = "CA" + uuid.uuid4().hex, "CA" + uuid.uuid4().hex
    t = {"n": 1}
    a = ToolContext(user_id=asyncio.run(db.guest_user(a_sid)), call_sid=a_sid, current_turn=lambda: t["n"],
                    current_text=lambda: "yes")
    b = ToolContext(user_id=asyncio.run(db.guest_user(b_sid)), call_sid=b_sid, current_turn=lambda: t["n"],
                    current_text=lambda: "yes")
    hold(a, t, "NVDA", 10)
    assert call(b, "get_portfolio")["holdings"] == []


def test_router_prompt_and_words():
    assert ("get_portfolio", {}) in plan("How is my portfolio doing today?")
    assert ("get_portfolio", {}) in plan("What's my profit today?")
    assert "Holdings" in SYSTEM_PROMPT and "never" in SYSTEM_PROMPT.split("Holdings")[1].lower()
    assert confirm.describe("holding_set", '{"symbol": "NVDA", "shares": 10}', True) == \
        "Done. I recorded 10 shares of Nvidia."
    assert confirm.describe("holding_remove", '{"symbol": "NVDA"}', True) == \
        "Done. I removed Nvidia from your demo holdings."
