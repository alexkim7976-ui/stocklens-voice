"""Week 3: alert watcher, alert calls, retries, quiet hours and the demo market event."""
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app import db
from app.worker.alert_watcher import alert_greeting, check_once, condition_met, in_quiet_hours
from tests.conftest import post_signed

ADMIN = {"Authorization": "Bearer " + "a" * 32}
OWNER = "+12025550123"
ACCOUNT = "AC" + "0" * 32


def et(hour: int, day: int = 15) -> float:
    return datetime(2026, 12, day, hour, 0, tzinfo=ZoneInfo("America/New_York")).timestamp()


@pytest.fixture
def owner_alert(client, app):
    """A clean slate with one owner alert: NVDA down 5% or more."""
    async def go():
        def q(conn):
            with db.tx(conn):
                conn.execute("UPDATE alerts SET status='deleted'")
                conn.execute("DELETE FROM market_overrides")
                conn.execute("DELETE FROM rate_events WHERE key='outbound:global'")   # daily cap is shared
        await db.run(q)
        uid = await db.owner_user(OWNER)

        def ins(conn):
            with db.tx(conn):
                return conn.execute("INSERT INTO alerts (user_id, symbol, direction, threshold_pct, created_at, "
                                    "updated_at) VALUES (?, 'NVDA', 'down', 5, 1, 1)", (uid,)).lastrowid
        return await db.run(ins)
    return asyncio.run(go())


def calls(app):
    return app.state.twilio.calls.created


def job_of(created: dict) -> str:
    return created["url"].split("job=")[1]


def check(client, force=True):
    return client.post(f"/admin/alerts/check-now?force={'true' if force else 'false'}", headers=ADMIN).json()


def status_of(alert_id):
    return asyncio.run(db.alert_status(alert_id))


# ---------- pure rules ----------

def test_condition_rules():
    assert condition_met("down", 5, -6.2) and not condition_met("down", 5, -4.9)
    assert condition_met("up", 3, 3.0) and not condition_met("up", 3, -9)
    assert condition_met("either", 4, -4.5) and condition_met("either", 4, 4.5)


def test_quiet_hours_wrap_midnight():
    tz = "America/New_York"
    assert in_quiet_hours(et(23), tz, 22, 8) and in_quiet_hours(et(3), tz, 22, 8)
    assert not in_quiet_hours(et(8), tz, 22, 8) and not in_quiet_hours(et(14), tz, 22, 8)


def test_greeting_says_why_we_called():
    g = alert_greeting({"alerts": [{"symbol": "NVDA", "direction": "down", "threshold_pct": 5.0,
                                    "change_pct": -6.2}]})
    assert "Nvidia is down 6.2 percent today, past your alert of 5 percent" in g
    assert "simulated" in g and "not advice" in g


# ---------- the full loop ----------

def test_no_call_without_a_market_event(client, app, owner_alert):
    check(client)
    assert calls(app) == []                          # simulated moves stay within 2.5%
    assert status_of(owner_alert)["status"] == "armed"


def test_market_event_fires_one_call_then_answered_closes_it(client, app, owner_alert):
    r = client.post("/admin/market", json={"symbol": "nvidia", "change_pct": -6.2, "minutes": 30}, headers=ADMIN)
    assert r.json()["symbol"] == "NVDA"
    res = check(client)["results"]
    assert res[0]["alerts"] == [owner_alert] and len(calls(app)) == 1
    assert calls(app)[0]["to"] == OWNER
    assert status_of(owner_alert)["status"] == "calling"

    check(client)                                    # already claimed: no second call
    assert len(calls(app)) == 1

    job = job_of(calls(app)[0])
    sid = "CA" + "9" * 32
    twiml = post_signed(client, "/voice/outbound-answer", {"CallSid": sid, "AccountSid": ACCOUNT},
                        query=f"job={job}").text
    assert "Nvidia is down 6.2 percent today" in twiml and "ConversationRelay" in twiml
    assert asyncio.run(db.get_call(sid))["mode"] == "alert"

    post_signed(client, "/voice/status", {"CallSid": sid, "CallStatus": "completed"}, query=f"job={job}")
    st = status_of(owner_alert)
    assert st["status"] == "triggered" and st["trigger_count"] == 1 and st["last_result"] == "answered"

    check(client)                                    # fired today: stays quiet
    assert len(calls(app)) == 1


def test_triggered_alert_rearms_next_day(client, app, owner_alert):
    asyncio.run(db.claim_alerts([owner_alert]))
    asyncio.run(db.finish_alert_call([owner_alert], True, 2, 600))
    asyncio.run(check_once(app.state.twilio, force=True, now=et(12, day=16)))   # the next day
    assert status_of(owner_alert)["status"] in ("armed", "calling")


def test_unanswered_call_retries_then_gives_up(client, app, owner_alert):
    client.post("/admin/market", json={"symbol": "NVDA", "change_pct": -7, "minutes": 60}, headers=ADMIN)
    check(client)
    job = job_of(calls(app)[0])
    post_signed(client, "/voice/status", {"CallSid": "CA" + "8" * 32, "CallStatus": "no-answer"},
                query=f"job={job}")
    st = status_of(owner_alert)
    assert st["status"] == "armed" and st["attempts"] == 1 and st["next_attempt_at"] is not None

    check(client)                                    # waiting out the retry delay
    assert len(calls(app)) == 1

    later = st["next_attempt_at"] + 1
    asyncio.run(check_once(app.state.twilio, force=True, now=later))
    assert len(calls(app)) == 2
    post_signed(client, "/voice/status", {"CallSid": "CA" + "7" * 32, "CallStatus": "busy"},
                query=f"job={job_of(calls(app)[1])}")
    st = status_of(owner_alert)
    assert st["status"] == "triggered" and st["last_result"] == "gave_up"   # 2 attempts max


def test_voicemail_counts_as_unanswered_and_hears_nothing_private(client, app, owner_alert):
    client.post("/admin/market", json={"symbol": "NVDA", "change_pct": -7}, headers=ADMIN)
    check(client)
    job = job_of(calls(app)[0])
    twiml = post_signed(client, "/voice/outbound-answer",
                        {"CallSid": "CA" + "6" * 32, "AccountSid": ACCOUNT, "AnsweredBy": "machine_start"},
                        query=f"job={job}").text
    assert "Nvidia" not in twiml and "Goodbye" in twiml
    post_signed(client, "/voice/status", {"CallSid": "CA" + "6" * 32, "CallStatus": "completed"},
                query=f"job={job}")
    assert status_of(owner_alert)["last_result"] == "no_answer"


def test_quiet_hours_block_unless_forced(client, app, owner_alert):
    asyncio.run(db.set_override("NVDA", -7, 30))
    res = asyncio.run(check_once(app.state.twilio, force=False, now=et(23)))
    assert res == [{"skipped": "quiet_hours"}] and calls(app) == []
    asyncio.run(check_once(app.state.twilio, force=True, now=et(23)))
    assert len(calls(app)) == 1


def test_guest_alerts_never_dial_out(client, app, owner_alert):
    async def go():
        uid = await db.guest_user("CA" + "5" * 32)

        def ins(conn):
            with db.tx(conn):
                conn.execute("INSERT INTO alerts (user_id, symbol, direction, threshold_pct, created_at, "
                             "updated_at) VALUES (?, 'AAPL', 'down', 5, 1, 1)", (uid,))
        await db.run(ins)
        await db.set_override("AAPL", -9, 30)
    asyncio.run(go())
    check(client)
    assert calls(app) == []


def test_admin_market_endpoint_is_protected_and_validated(client, owner_alert):
    assert client.post("/admin/market", json={"symbol": "NVDA", "change_pct": -6}).status_code == 401
    assert client.post("/admin/alerts/check-now").status_code == 401
    bad = [{"symbol": "ZZZZ", "change_pct": -6}, {"symbol": "NVDA", "change_pct": -60},
           {"symbol": "NVDA", "change_pct": -6, "minutes": 999}]
    for body in bad:
        assert client.post("/admin/market", json=body, headers=ADMIN).status_code == 400
    assert client.delete("/admin/market", headers=ADMIN).json() == {"ok": True}


def test_alert_call_session_knows_why_it_called(client, app):
    from app.voice.session import CallSession
    from app.worker.alert_watcher import alert_note
    ctx = {"alerts": [{"symbol": "NVDA", "direction": "down", "threshold_pct": 5.0, "change_pct": -6.2}]}
    s = CallSession(None, "CAx", "alert", app.state.llm, user_id=1, can_call=True,
                    greeting=alert_greeting(ctx), extra_note=alert_note(ctx))
    assert "outbound alert call" in s.system and "NVDA: -6.2%" in s.system
    assert "Nvidia is down 6.2 percent" in s.system
