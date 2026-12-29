"""Morning briefing call: on weekdays the owner gets one short call with the day's moves.
Written before the code. It reuses the alert call's path (job token, owner-only dialing,
voicemail rule, retries), so the same protections apply."""
import asyncio
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from app import db
from app.config import Settings, get_settings
from app.worker.alert_watcher import check_once
from app.worker.briefing import briefing_greeting, briefing_note, in_briefing_window
from tests.conftest import ACCOUNT, post_signed, sign

ADMIN = {"Authorization": "Bearer " + "a" * 32}
OWNER = "+12025550123"
TZ = "America/New_York"


def et(hour, minute=0, day=15, month=12, year=2026):       # 2026-12-15 is a Tuesday
    return datetime(year, month, day, hour, minute, tzinfo=ZoneInfo(TZ)).timestamp()


def calls(app):
    return app.state.twilio.calls.created


def job_of(created):
    return created["url"].split("job=")[1]


def run_pass(app, now):
    return asyncio.run(check_once(app.state.twilio, now=now))


def answer(client, created, sid, answered_by="human"):
    """The verdict is known at pickup here; tests/test_no_dead_air.py covers it arriving later."""
    params = {"CallSid": sid, "AccountSid": ACCOUNT, "AnsweredBy": answered_by}
    return post_signed(client, "/voice/outbound-answer", params, f"job={job_of(created)}").text


def finish(client, created, sid, status="completed"):
    post_signed(client, "/voice/status", {"CallSid": sid, "CallStatus": status}, f"job={job_of(created)}")


@pytest.fixture
def briefing(client, app, monkeypatch):
    """Briefing switched on at 9:00 New York time, with a clean slate."""
    s = get_settings()
    monkeypatch.setattr(s, "briefing_enabled", True)
    monkeypatch.setattr(s, "briefing_hour", 9)
    monkeypatch.setattr(s, "quiet_start_hour", 22)
    monkeypatch.setattr(s, "quiet_end_hour", 8)

    def q(conn):
        with db.tx(conn):
            conn.execute("UPDATE alerts SET status='deleted'")
            conn.execute("DELETE FROM watchlist")               # the briefing starts with it
            conn.execute("DELETE FROM market_overrides")
            conn.execute("DELETE FROM rate_events WHERE key='outbound:global'")
            conn.execute("UPDATE outbound_jobs SET mode='briefing_old' WHERE mode='briefing'")
    asyncio.run(db.run(q))
    return app


CTX = {"hour": 9, "quotes": [{"symbol": "AAPL", "change_pct": -1.5, "price": 209.2},
                             {"symbol": "NVDA", "change_pct": 2.0, "price": 134.4},
                             {"symbol": "MSFT", "change_pct": 0.0, "price": 448.1}], "spy_change_pct": 0.4}


# ---------- pure rules ----------

def test_window_is_two_hours_from_the_set_hour_on_weekdays():
    assert in_briefing_window(et(9), TZ, 9) and in_briefing_window(et(10, 59), TZ, 9)
    assert not in_briefing_window(et(8, 59), TZ, 9) and not in_briefing_window(et(11), TZ, 9)
    assert not in_briefing_window(et(9, 30, day=19), TZ, 9)          # Saturday
    assert not in_briefing_window(et(9, 30, day=20), TZ, 9)          # Sunday
    assert in_briefing_window(et(9, 30, day=21), TZ, 9)              # Monday


def test_greeting_is_short_says_simulated_and_leads_with_the_biggest_move():
    g = briefing_greeting(CTX)
    assert g.startswith("Good morning")
    assert g.index("Nvidia is up 2 percent") < g.index("Apple is down 1.5 percent") < g.index("Microsoft is flat")
    assert "simulated" in g and g.endswith("?") and "$" not in g and "%" not in g
    assert len(g.split()) <= 36                                       # it can't be interrupted, so keep it short
    assert briefing_greeting({**CTX, "hour": 15}).startswith("Hello")
    assert "advice" not in g and "buy" not in g


def test_note_tells_the_model_why_it_called_and_forbids_advice():
    note = briefing_note(CTX)
    assert "briefing" in note and "NVDA: +2.0%" in note and "Never advise" in note


def test_settings_reject_a_briefing_inside_quiet_hours_or_an_unknown_stock():
    base = dict(public_base_url="https://x.test", twilio_account_sid="AC1", twilio_auth_token="t",
                twilio_number="+12025550100", gemini_api_key="k", gemini_model="m", owner_phone=OWNER,
                admin_token="a" * 32, _env_file=None)
    Settings(**base, briefing_enabled=True, briefing_hour=9)
    Settings(**base, briefing_enabled=False, briefing_hour=3)         # off: the hour doesn't matter
    with pytest.raises(ValidationError):
        Settings(**base, briefing_enabled=True, briefing_hour=3)      # 22-8 is quiet
    with pytest.raises(ValidationError):
        Settings(**base, briefing_symbols="NVDA,NOPE")
    with pytest.raises(ValidationError):
        Settings(**base, briefing_hour=24)
    assert get_settings().briefing_enabled is False                   # off unless switched on


# ---------- the daily call ----------

def test_off_by_default_places_no_call(client, app):
    run_pass(app, et(9, 5, day=8))
    assert calls(app) == []


def test_one_call_in_the_window_and_none_outside_it(briefing, client):
    run_pass(briefing, et(8, 30))
    run_pass(briefing, et(9, 30, day=19))                             # Saturday
    assert calls(briefing) == []
    res = run_pass(briefing, et(9, 5))
    assert len(calls(briefing)) == 1 and calls(briefing)[0]["to"] == OWNER
    assert res[-1]["briefing"] == "placed"
    run_pass(briefing, et(9, 6))                                      # still ringing: no second call
    assert len(calls(briefing)) == 1
    job = asyncio.run(db.get_job(job_of(calls(briefing)[0])))
    assert job["mode"] == "briefing" and [q["symbol"] for q in job["context"]["quotes"]] == ["NVDA", "AAPL", "MSFT"]


def test_answered_briefing_reads_the_moves_and_is_done_for_the_day(briefing, client):
    run_pass(briefing, et(9, 5, day=16))
    twiml = answer(client, calls(briefing)[0], "CAbrief1")
    assert "<ConversationRelay" in twiml and 'welcomeGreetingInterruptible="none"' in twiml
    assert "Good morning" in twiml and "simulated" in twiml and "Nvidia is" in twiml
    assert asyncio.run(db.get_call("CAbrief1"))["mode"] == "briefing"
    finish(client, calls(briefing)[0], "CAbrief1")
    for minute in (20, 40, 59):
        run_pass(briefing, et(9 + (minute == 59), minute, day=16))
    assert len(calls(briefing)) == 1
    run_pass(briefing, et(9, 5, day=17))                              # the next weekday
    assert len(calls(briefing)) == 2


def test_voicemail_hears_nothing_private_then_one_retry_then_it_gives_up(briefing, client):
    run_pass(briefing, et(9, 0, day=22))
    twiml = answer(client, calls(briefing)[0], "CAbrief2", answered_by="machine_start")
    assert "Nvidia" not in twiml and "<ConversationRelay" not in twiml and "Goodbye" in twiml
    finish(client, calls(briefing)[0], "CAbrief2")
    run_pass(briefing, et(9, 5, day=22))                              # too soon (retry is 10 minutes)
    assert len(calls(briefing)) == 1
    run_pass(briefing, et(9, 12, day=22))
    assert len(calls(briefing)) == 2
    finish(client, calls(briefing)[1], "CAbrief2b", status="no-answer")
    run_pass(briefing, et(9, 30, day=22))                             # ALERT_MAX_ATTEMPTS = 2: stop for today
    assert len(calls(briefing)) == 2


def test_briefing_covers_the_owners_alert_stocks_first(briefing, client):
    async def add():
        uid = await db.owner_user(OWNER)

        def ins(conn):
            with db.tx(conn):
                for sym in ("TSLA", "AMD"):
                    conn.execute("INSERT INTO alerts (user_id, symbol, direction, threshold_pct, created_at, "
                                 "updated_at) VALUES (?, ?, 'down', 5, 1, 1)", (uid, sym))
        await db.run(ins)
    asyncio.run(add())
    run_pass(briefing, et(9, 5, day=23))
    job = asyncio.run(db.get_job(job_of(calls(briefing)[0])))
    assert [q["symbol"] for q in job["context"]["quotes"]] == ["TSLA", "AMD", "NVDA"]


def test_briefing_waits_while_an_alert_call_is_in_progress(briefing, client):
    async def add():
        uid = await db.owner_user(OWNER)

        def ins(conn):
            with db.tx(conn):
                conn.execute("INSERT INTO alerts (user_id, symbol, direction, threshold_pct, status, created_at, "
                             "updated_at) VALUES (?, 'NVDA', 'down', 5, 'calling', ?, ?)",
                             (uid, et(9, 4, day=24), et(9, 4, day=24)))
        await db.run(ins)
    asyncio.run(add())
    run_pass(briefing, et(9, 5, day=24))
    assert calls(briefing) == []


def test_a_refused_dial_counts_as_an_attempt_and_is_retried(briefing, client, monkeypatch):
    from twilio.base.exceptions import TwilioRestException
    real = briefing.state.twilio.calls.create
    monkeypatch.setattr(briefing.state.twilio.calls, "create",
                        lambda **kw: (_ for _ in ()).throw(TwilioRestException(400, "uri", "nope")))
    res = run_pass(briefing, et(9, 0, day=28))
    assert res[-1]["briefing"] == "failed"
    monkeypatch.setattr(briefing.state.twilio.calls, "create", real)
    run_pass(briefing, et(9, 12, day=28))
    assert len(calls(briefing)) == 1


# ---------- the conversation ----------

def test_briefing_call_knows_why_it_called_and_yes_fetches_the_comparison(briefing, client):
    seen = []

    class LLM:
        async def stream(self, system, history, run_tool=None):
            seen.append(system)
            yield "ok"

    briefing.state.llm = LLM()
    run_pass(briefing, et(9, 5, day=29))
    answer(client, calls(briefing)[0], "CAbrief3")
    with client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})}) as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": "CAbrief3", "accountSid": ACCOUNT}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "Yes", "last": True}))
        while not ws.receive_json()["last"]:
            pass
    assert "morning briefing call to the owner" in seen[0] and "Good morning" in seen[0]
    # The two biggest movers are fetched; which two depends on the day's simulated moves.
    assert "get_market_context" in seen[0]
    assert sum(f'"symbol": "{sym}"' in seen[0] for sym in ("NVDA", "AAPL", "MSFT")) == 2


# ---------- demo trigger ----------

def test_admin_can_trigger_a_briefing_now(briefing, client):
    assert client.post("/admin/briefing/call-now").status_code == 401
    r = client.post("/admin/briefing/call-now", headers=ADMIN)       # any time of day, even when not due
    assert r.status_code == 200 and r.json()["ok"] is True
    assert len(calls(briefing)) == 1 and calls(briefing)[0]["to"] == OWNER
    assert asyncio.run(db.get_job(job_of(calls(briefing)[0])))["mode"] == "briefing"


def test_admin_trigger_works_even_when_the_daily_briefing_is_off(client, app):
    def q(conn):
        with db.tx(conn):
            conn.execute("DELETE FROM rate_events WHERE key='outbound:global'")
    asyncio.run(db.run(q))
    assert client.post("/admin/briefing/call-now", headers=ADMIN).status_code == 200
    assert len(calls(app)) == 1
