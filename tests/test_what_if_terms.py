"""H: what-if arithmetic on demo holdings, and reviewed explanations of common terms."""
import asyncio
import uuid

import pytest

from app import db
from app.agent.glossary import TERMS
from app.agent.router import plan
from app.agent.speech import clean
from app.agent.tools import ToolContext, run_tool


@pytest.fixture
def ctx(client):
    sid = "CA" + uuid.uuid4().hex
    turn = {"n": 1}
    return ToolContext(user_id=asyncio.run(db.guest_user(sid)), call_sid=sid, current_turn=lambda: turn["n"],
                       current_text=lambda: "yes"), turn


def call(c, name, **args):
    return asyncio.run(run_tool(c, name, args))


def hold(c, turn, sym, n):
    call(c, "propose_holding_change", symbol=sym, action="set", shares=n)
    turn["n"] += 1
    call(c, "confirm_pending")


def test_one_stock_or_everything(ctx):
    c, turn = ctx
    hold(c, turn, "NVDA", 10)
    hold(c, turn, "AAPL", 5)
    p = call(c, "get_portfolio")
    nvda = p["holdings"][0]["value_usd"]
    r = call(c, "what_if", symbol="nvidia", change_pct=-10)
    assert r["difference_usd"] == round(-nvda * 0.1, 2)
    assert r["value_now_usd"] == p["total_value_usd"]
    assert r["value_then_usd"] == round(r["value_now_usd"] + r["difference_usd"], 2)
    every = call(c, "what_if", change_pct=20)
    assert every["difference_usd"] == round(p["total_value_usd"] * 0.2, 2)
    assert "not a prediction" in r["note"]


def test_what_if_input(ctx):
    c, turn = ctx
    assert call(c, "what_if", change_pct=-10)["error"] == "no_holdings"
    hold(c, turn, "NVDA", 1)
    assert call(c, "what_if", symbol="AAPL", change_pct=-10)["error"] == "not_held"
    for bad in (0, -101, 1001):
        assert call(c, "what_if", change_pct=bad)["error"] == "invalid_input"


def test_terms_are_short_and_speakable():
    assert len(TERMS) >= 25
    for names, text in TERMS.items():
        assert 5 <= len(text.split()) <= 40, names
        assert text == clean(text) and "should buy" not in text.lower() and "good investment" not in text.lower()


def test_explain_term_by_any_of_its_names(ctx):
    c, _ = ctx
    a = call(c, "explain_term", term="ETF")
    assert a["explanation"] == call(c, "explain_term", term="exchange traded funds")["explanation"]
    assert call(c, "explain_term", term="P/E ratio")["explanation"] == \
        call(c, "explain_term", term="price to earnings ratio")["explanation"]
    assert call(c, "explain_term", term="flux capacitor")["error"] == "not_in_glossary"


def test_router_prefetches_only_a_plain_definition_question():
    assert plan("What is an ETF?") == [("explain_term", {"term": "etf"})]
    assert plan("What does market cap mean?") == [("explain_term", {"term": "market cap"})]
    assert plan("What's my portfolio worth?") == [("get_portfolio", {})]
    assert not any(n == "explain_term" for n, _ in plan("What is Nvidia's price?"))
