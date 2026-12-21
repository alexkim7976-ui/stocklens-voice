"""Watchlist by voice. Written before the code.

"Add Tesla to my watchlist" is a write, so it follows the alert rules: the model proposes, the
caller says yes on the very next turn, the server commits. The morning briefing reads the
owner's watchlist first."""
import asyncio
import uuid

import pytest

from app import db
from app.agent import confirm
from app.agent.router import plan
from app.agent.tools import MAX_WATCHLIST, ToolContext, run_tool
from app.voice.session import CallSession

OWNER = "+12025550123"


@pytest.fixture
def ctx(app, client):
    sid = "CA" + uuid.uuid4().hex
    uid = asyncio.run(db.guest_user(sid))
    turn = {"n": 1}
    return ToolContext(user_id=uid, call_sid=sid, current_turn=lambda: turn["n"], current_text=lambda: "yes"), turn


def call(c, name, **args):
    return asyncio.run(run_tool(c, name, args))


def add(c, turn, symbol):
    p = call(c, "propose_watchlist_change", symbol=symbol, action="add")
    turn["n"] += 1
    return p, call(c, "confirm_pending")


def test_add_needs_confirmation_then_lists(ctx):
    c, turn = ctx
    p = call(c, "propose_watchlist_change", symbol="tesla", action="add")
    assert p["status"] == "awaiting_caller_confirmation" and p["summary"] == "Add TSLA to your watchlist"
    assert call(c, "list_watchlist")["symbols"] == []                 # not saved yet
    turn["n"] = 2
    assert call(c, "confirm_pending")["status"] == "committed"
    assert call(c, "list_watchlist")["symbols"] == ["TSLA"]


def test_remove_needs_confirmation(ctx):
    c, turn = ctx
    add(c, turn, "TSLA")
    p = call(c, "propose_watchlist_change", symbol="TSLA", action="remove")
    assert p["summary"] == "Remove TSLA from your watchlist"
    assert call(c, "list_watchlist")["symbols"] == ["TSLA"]
    turn["n"] += 1
    call(c, "confirm_pending")
    assert call(c, "list_watchlist")["symbols"] == []


def test_duplicates_unknown_stocks_missing_and_the_limit(ctx):
    c, turn = ctx
    add(c, turn, "NVDA")
    assert call(c, "propose_watchlist_change", symbol="NVDA", action="add")["error"] == "already_watching"
    assert call(c, "propose_watchlist_change", symbol="AAPL", action="remove")["error"] == "not_on_watchlist"
    assert call(c, "propose_watchlist_change", symbol="ZZZZ", action="add")["error"] == "invalid_input"
    assert call(c, "propose_watchlist_change", symbol="NVDA", action="buy")["error"] == "invalid_input"
    assert call(c, "propose_watchlist_change", symbol="SPY", action="add")["error"] == "invalid_input"   # stocks only
    for sym in ("AAPL", "MSFT", "GOOGL", "AMZN", "META", "TSLA", "NFLX", "AMD", "JPM"):
        add(c, turn, sym)
    assert len(call(c, "list_watchlist")["symbols"]) == MAX_WATCHLIST == 10


def test_watchlists_are_private(app, client):
    a_sid, b_sid = "CA" + uuid.uuid4().hex, "CA" + uuid.uuid4().hex
    a, b = asyncio.run(db.guest_user(a_sid)), asyncio.run(db.guest_user(b_sid))
    t = {"n": 1}
    ca = ToolContext(user_id=a, call_sid=a_sid, current_turn=lambda: t["n"], current_text=lambda: "yes")
    cb = ToolContext(user_id=b, call_sid=b_sid, current_turn=lambda: t["n"], current_text=lambda: "yes")
    add(ca, t, "NVDA")
    assert call(cb, "list_watchlist")["symbols"] == []


def test_server_side_yes_and_keypad_work_for_watchlist_changes(app, client):
    class LLM:
        async def stream(self, system, history, run_tool=None):
            if "watchlist" in history[-1].text.lower():
                r = await run_tool("propose_watchlist_change", {"symbol": "AMD", "action": "add"})
                yield r["summary"] + ". Should I save that?"
            else:
                yield "model should not be asked"

    class Sock:
        async def send_json(self, p):
            pass

    async def go():
        uid = await db.guest_user("CAwatch1")
        s = CallSession(Sock(), "CAwatch1", "inbound", LLM(), user_id=uid)
        w = asyncio.create_task(s.writer())
        await s.on_prompt("Add AMD to my watchlist")
        await s.task
        await s.on_dtmf("1")
        await s.task
        w.cancel()
        return s, await db.list_watchlist(uid)

    s, wl = asyncio.run(go())
    assert wl == ["AMD"] and s.history[-1].text == "Done. AMD is on your watchlist."


def test_describe_and_pending_summary():
    assert confirm.describe("watch_remove", '{"symbol": "TSLA"}', False) == "Done. I removed Tesla from your watchlist."
    assert confirm.pending_summary("watch_add", '{"symbol": "TSLA"}') == "add TSLA to the watchlist"


def test_watchlist_questions_prefetch_the_list():
    assert ("list_watchlist", {}) in plan("What's on my watchlist?")
    assert ("list_watchlist", {}) not in plan("How is Nvidia doing?")


def test_briefing_uses_the_owners_watchlist_first(app, client, monkeypatch):
    from app.worker import briefing

    async def go():
        uid = await db.owner_user(OWNER)

        def q(conn):
            with db.tx(conn):
                conn.execute("DELETE FROM watchlist")
                conn.execute("UPDATE alerts SET status='deleted'")
                conn.execute("INSERT INTO watchlist (user_id, symbol, created_at) VALUES (?, 'META', 1), (?, 'JPM', 2)",
                             (uid, uid))
                conn.execute("INSERT INTO alerts (user_id, symbol, direction, threshold_pct, created_at, updated_at) "
                             "VALUES (?, 'AMD', 'down', 5, 1, 1)", (uid,))
        await db.run(q)
        return await briefing.build_context(1_800_000_000)

    ctx = asyncio.run(go())
    assert [q["symbol"] for q in ctx["quotes"]] == ["META", "JPM", "AMD"]
