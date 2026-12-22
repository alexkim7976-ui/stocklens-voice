"""F4 + F5: "Compare Nvidia and AMD" and "How did Tesla do this week?". Read-only tools, and the
router fetches them before the model answers. Written before the code."""
import asyncio
from datetime import datetime, timezone

import pytest

from app.agent.router import find_symbols, plan
from app.agent.tools import ToolContext, run_tool
from app.market.mock import MockMarket

ctx = ToolContext(user_id=1, call_sid="CAx", current_turn=lambda: 1)
WED = datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc)


def call(name, **args):
    return asyncio.run(run_tool(ctx, name, args))


# ---------- F4 compare ----------

def test_compare_two_stocks():
    r = call("compare_stocks", symbol_a="nvidia", symbol_b="AMD")
    a, b = r["stocks"]
    assert (a["symbol"], b["symbol"]) == ("NVDA", "AMD") and r["data_mode"] == "simulated"
    assert r["difference_pct"] == round(a["change_pct_today"] - b["change_pct_today"], 2)
    assert r["stronger_today"] in ("NVDA", "AMD", "even")
    assert "spy_change_pct" in r and "relative_to_spy_pct" in a


def test_compare_needs_two_different_known_stocks():
    assert call("compare_stocks", symbol_a="NVDA", symbol_b="NVDA")["error"] == "invalid_input"
    assert call("compare_stocks", symbol_a="NVDA", symbol_b="ZZZZ")["error"] == "invalid_input"


def test_symbols_come_in_the_order_spoken():
    assert find_symbols("Compare Nvidia and AMD") == ["NVDA", "AMD"]
    assert find_symbols("AAPL or Microsoft") == ["AAPL", "MSFT"]


@pytest.mark.parametrize("text", ["Compare Nvidia and AMD", "Nvidia versus AMD", "nvidia vs amd today",
                                  "Which is doing better, Nvidia or AMD?"])
def test_router_fetches_the_comparison(text):
    assert plan(text) == [("compare_stocks", {"symbol_a": "NVDA", "symbol_b": "AMD"})]


def test_one_stock_and_compare_still_means_the_market():
    assert ("get_market_context", {"symbol": "NVDA"}) in plan("Compare Nvidia with the market")


# ---------- F5 this week ----------

def test_week_is_five_sessions_ending_today_and_adds_up():
    m = MockMarket(now=lambda: WED)
    w = m.week("TSLA")
    days = w["days"]
    assert len(days) == 5 and days[-1]["date"] == "2026-12-16" and days[0]["date"] == "2026-12-10"
    assert all(datetime.fromisoformat(d["date"]).weekday() < 5 for d in days)
    q = m.quote("TSLA")
    assert days[-1]["close"] == q.price and days[-1]["change_pct"] == q.change_pct
    for prev, cur in zip(days, days[1:]):
        assert abs(cur["close"] - prev["close"] * (1 + cur["change_pct"] / 100)) < 0.02
    start = days[0]["close"] / (1 + days[0]["change_pct"] / 100)
    assert abs(w["week_change_pct"] - (days[-1]["close"] / start - 1) * 100) < 0.01
    assert w["best_day"]["change_pct"] == max(d["change_pct"] for d in days)
    assert w["worst_day"]["change_pct"] == min(d["change_pct"] for d in days)
    assert m.week("TSLA") == w                                          # the demo replays the same way


def test_week_on_a_monday_skips_the_weekend():
    mon = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)
    dates = [d["date"] for d in MockMarket(now=lambda: mon).week("AAPL")["days"]]
    assert dates == ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14"]


def test_a_demo_event_moves_today_in_the_week():
    m = MockMarket(now=lambda: WED)
    assert m.week("NVDA", {"NVDA": -6.2})["days"][-1]["change_pct"] == -6.2


def test_week_tool_and_router():
    r = call("get_week", symbol="tesla")
    assert r["symbol"] == "TSLA" and len(r["days"]) == 5 and r["data_mode"] == "simulated"
    assert ("get_week", {"symbol": "TSLA"}) in plan("How did Tesla do this week?")
    assert ("get_week", {"symbol": "NVDA"}) in plan("And over the last five days?", ["NVDA"])
    assert not any(n == "get_week" for n, _ in plan("How is Tesla doing today?"))
