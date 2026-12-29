"""Speech normalization, STT hints, pre-fetch routing and the alert-state schema."""
import asyncio
import uuid

from app import db
from app.agent.confirm import describe
from app.agent.router import plan
from app.agent.speech import SpeechFilter, normalize
from app.agent.tools import ToolContext, run_tool
from tests.conftest import todays


# ---------- ① speech normalization ----------

def test_prices_percents_and_tickers_are_spoken_the_same_way():
    assert normalize("NVDA is at $132.66") == "Nvidia is at 132 dollars and 66 cents"
    assert normalize("$132.00") == "132 dollars"
    assert normalize("$1.5") == "1 dollar and 50 cents"
    assert normalize("down 6.24% today") == "down 6.2 percent today"
    assert normalize("NVDA -6.2% while SPY +0.4%") == "Nvidia down 6.2 percent while the S and P 500 up 0.4 percent"
    assert normalize("fell -3%") == "fell 3 percent"
    assert normalize("NVDAX and AMD") == "NVDAX and AMD"      # only whole tickers


def test_numbers_split_across_stream_chunks():
    f = SpeechFilter()
    chunks = ["Nvidia is $13", "2.6", "6, down ", "-6", ".2", "% today."]
    out = "".join(f.feed(c) for c in chunks) + f.flush()
    assert out == "Nvidia is 132 dollars and 66 cents, down 6.2 percent today."


# ---------- ② STT hints ----------

def test_twiml_carries_symbol_hints(client, app):
    from app.voice.twiml import relay_twiml
    xml = relay_twiml("hi", {})
    assert 'hints="' in xml and "NVDA, Nvidia" in xml and "AAPL, Apple" in xml


# ---------- ③ pre-fetch ----------

def test_plan_finds_stocks_topics_and_follow_ups():
    assert plan("How is Nvidia doing?") == [("get_quote", {"symbol": "NVDA"})]
    names = [n for n, _ in plan("Why did NVDA drop compared to the market?")]
    assert names == ["get_quote", "get_market_context", "get_news"]
    assert plan("What alerts do I have?") == [("list_alerts", {})]
    assert plan("Why did it move?", ["NVDA"])[0] == ("get_quote", {"symbol": "NVDA"})
    assert plan("yes", ["NVDA"]) == []
    assert plan("tell me a joke") == []
    # Capped at two stocks; two stocks plus "compare" is one comparison lookup (F4).
    assert plan("compare aapl, microsoft and tesla") == [("compare_stocks", {"symbol_a": "AAPL", "symbol_b": "MSFT"})]


def test_prefetch_goes_into_the_prompt_and_skips_a_round_trip(client, app):
    from app.voice.session import CallSession
    seen = []

    class LLM:
        async def stream(self, system, history, run_tool=None):
            seen.append(system)
            yield f"Nvidia is {todays('NVDA')[0]} today."

    class WS:
        async def send_text(self, t):
            pass

    async def go():
        sid = "CA" + uuid.uuid4().hex
        uid = await db.guest_user(sid)
        s = CallSession(WS(), sid, "inbound", LLM(), user_id=uid)
        w = asyncio.create_task(s.writer())
        await s.on_prompt("How is Nvidia doing?")
        await s.task
        await s.on_prompt("Why did it move?")
        await s.task
        w.cancel()
        return s

    s = asyncio.run(go())
    assert "Data already fetched" in seen[0] and "get_quote" in seen[0]
    assert "get_market_context" in seen[1] and "get_news" in seen[1]   # "it" -> NVDA
    assert s.history[1].text == f"Nvidia is {todays('NVDA')[1]} today."


# ---------- ④ alert states + owner-only calling ----------

def test_alert_states_and_owner_only_watch_list(client, app):
    async def go():
        owner = await db.owner_user("+15550000001")
        guest_sid = "CA" + uuid.uuid4().hex
        guest = await db.guest_user(guest_sid)
        results = {}
        for uid, sid, can_call in ((owner, "CA" + uuid.uuid4().hex, True), (guest, guest_sid, False)):
            turn = {"n": 1}
            ctx = ToolContext(user_id=uid, call_sid=sid, current_turn=lambda t=turn: t["n"], can_call=can_call,
                              current_text=lambda: "yes")
            p = await run_tool(ctx, "propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
            turn["n"] += 1
            await run_tool(ctx, "confirm_pending", {})
            results[can_call] = p["summary"]
        return owner, guest, results, await db.alerts_to_watch()

    owner, guest, summaries, watch = asyncio.run(go())
    assert summaries[True].startswith("Call you when NVDA falls 5%")
    assert "only go to the owner's phone" in summaries[False]
    users = {a["user_id"] for a in watch}
    assert owner in users and guest not in users


def test_new_states_are_allowed_and_still_listed(client, app):
    async def go():
        uid = await db.guest_user("CA" + uuid.uuid4().hex)

        def q(conn):
            with db.tx(conn):
                now = 1.0
                conn.execute("INSERT INTO alerts (user_id, symbol, direction, threshold_pct, status, created_at, "
                             "updated_at) VALUES (?, 'AAPL', 'up', 3, 'triggered', ?, ?)", (uid, now, now))
        await db.run(q)
        return await db.list_alerts(uid)

    alerts = asyncio.run(go())
    assert [a["symbol"] for a in alerts] == ["AAPL"]


def test_describe_matches_policy():
    payload = '{"symbol": "NVDA", "direction": "down", "threshold_pct": 5.0}'
    assert describe("create_alert", payload, True) == "Done. I'll call you when NVDA falls 5% or more in a day."
    assert "only the owner's phone" in describe("create_alert", payload, False)
