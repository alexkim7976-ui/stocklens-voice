"""G1 + G4: "How's the market today?" and "Which alerts fired this week?". Read-only tools,
pre-fetched by the router. Written before the code."""
import asyncio
import time
import uuid

from app import db
from app.agent.router import plan
from app.agent.tools import ToolContext, run_tool

ctx = ToolContext(user_id=1, call_sid="CAov", current_turn=lambda: 1)


def call(c, name, **args):
    return asyncio.run(run_tool(c, name, args))


# ---------- G1 market overview ----------

def test_overview_covers_the_market_and_sectors():
    r = call(ctx, "get_market_overview")
    assert r["data_mode"] == "simulated"
    assert set(r["spy"]) == {"name", "price_usd", "change_pct"} and "change_pct" in r["qqq"]
    assert [s["symbol"] for s in r["sectors"]] and len(r["sectors"]) == 4
    changes = [s["change_pct"] for s in r["sectors"]]
    assert changes == sorted(changes, reverse=True)                      # strongest sector first
    assert r["best_sector"]["symbol"] == r["sectors"][0]["symbol"]
    assert r["worst_sector"]["symbol"] == r["sectors"][-1]["symbol"]


def test_overview_sees_a_demo_market_event():
    import dataclasses
    boosted = dataclasses.replace(ctx)
    boosted.scenario = {"XLF": 9.9}
    r = call(boosted, "get_market_overview")
    assert r["best_sector"]["symbol"] == "XLF" and r["best_sector"]["change_pct"] == 9.9


def test_router_fetches_the_overview_without_a_stock():
    assert plan("How is the market doing today?") == [("get_market_overview", {})]
    assert plan("How are the markets?") == [("get_market_overview", {})]
    names = [n for n, _ in plan("Why did NVDA drop compared to the market?")]
    assert names == ["get_quote", "get_market_context", "get_news"]      # a stock still wins
    assert [n for n, _ in plan("Why did it move?", ["NVDA"])][0] == "get_quote"   # follow-up unchanged


# ---------- G4 alert history ----------

def new_owner_ctx():
    sid = "CA" + uuid.uuid4().hex
    uid = asyncio.run(db.guest_user(sid))
    turn = {"n": 1}
    return ToolContext(user_id=uid, call_sid=sid, current_turn=lambda: turn["n"], current_text=lambda: "yes"), turn


def test_history_lists_what_fired_this_week(client):
    c, turn = new_owner_ctx()
    call(c, "propose_alert", symbol="NVDA", direction="down", threshold_pct=5)
    turn["n"] += 1
    aid = call(c, "confirm_pending")["details"]["alert_id"]

    def fired(conn):
        with db.tx(conn):
            conn.execute("UPDATE alerts SET status='triggered', last_result='answered', last_triggered_at=? "
                         "WHERE id=?", (time.time() - 2 * 86400, aid))
    asyncio.run(db.run(fired))
    r = call(c, "list_alert_history")
    assert r["window_days"] == 7 and len(r["fired"]) == 1
    e = r["fired"][0]
    assert e["symbol"] == "NVDA" and e["result"] == "answered" and e["days_ago"] == 2
    assert "5" in e["what"] and "falls" in e["what"]


def test_history_skips_old_and_never_fired(client):
    c, turn = new_owner_ctx()
    call(c, "propose_alert", symbol="AAPL", direction="up", threshold_pct=3)
    turn["n"] += 1
    aid = call(c, "confirm_pending")["details"]["alert_id"]
    assert call(c, "list_alert_history")["fired"] == []                 # armed, never fired

    def old(conn):
        with db.tx(conn):
            conn.execute("UPDATE alerts SET status='triggered', last_result='gave_up', last_triggered_at=? "
                         "WHERE id=?", (time.time() - 9 * 86400, aid))
    asyncio.run(db.run(old))
    assert call(c, "list_alert_history")["fired"] == []                 # older than the window


def test_router_fetches_history():
    assert ("list_alert_history", {}) in plan("Which alerts fired this week?")
    assert ("list_alert_history", {}) in plan("What triggered recently?")


def test_market_words_after_a_stock():
    assert ("get_market_context", {"symbol": "NVDA"}) in plan("What about the market?", ["NVDA"])
    assert plan("How is the market doing today?", ["NVDA"]) == [("get_market_overview", {})]


def test_a_history_question_does_not_also_fetch_the_last_stocks_week():
    assert plan("Which alerts fired this week?", ["TSLA"]) == [("list_alerts", {}), ("list_alert_history", {})]
