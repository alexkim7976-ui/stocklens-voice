"""G3: "Call me tomorrow at 8" schedules one briefing call by voice. A write (propose, yes,
commit); the watcher places it when due; pausing calls holds it. Written before the code."""
import asyncio
import time
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import db
from app.agent.tools import ToolContext, run_tool
from app.config import get_settings

ADMIN = {"Authorization": "Bearer " + "a" * 32}
OWNER = "+12025550123"


@pytest.fixture
def owner(client, owner_alert):
    uid = asyncio.run(db.owner_user(OWNER))

    def clean(conn):
        with db.tx(conn):
            conn.execute("DELETE FROM scheduled_briefings")
            conn.execute("UPDATE users SET calls_paused_until=NULL")
    asyncio.run(db.run(clean))
    sid = "CAsch" + uuid.uuid4().hex[:8]
    turn = {"n": 1}
    yield ToolContext(user_id=uid, call_sid=sid, current_turn=lambda: turn["n"], can_call=True, is_owner=True,
                      current_text=lambda: "yes"), turn, uid
    asyncio.run(db.run(clean))


def call(c, name, **args):
    return asyncio.run(run_tool(c, name, args))


def agree(c, turn):
    turn["n"] += 1
    return call(c, "confirm_pending")


def pending(uid):
    def q(conn):
        return [dict(r) for r in conn.execute(
            "SELECT * FROM scheduled_briefings WHERE user_id=? AND state='pending'", (uid,))]
    return asyncio.run(db.run(q))


def test_tomorrow_at_ten_is_scheduled_after_a_yes(owner):
    c, turn, uid = owner
    p = call(c, "propose_schedule_briefing", action="schedule", day="tomorrow", hour=10)
    assert p["summary"] == "Call you with a market briefing tomorrow at 10 AM New York time"
    assert pending(uid) == []                                            # nothing before the yes
    assert agree(c, turn)["status"] == "committed"
    rows = pending(uid)
    local = datetime.fromtimestamp(rows[0]["fire_at"], ZoneInfo(get_settings().quiet_tz))
    want = (datetime.now(ZoneInfo(get_settings().quiet_tz)) + timedelta(days=1)).date()
    assert len(rows) == 1 and (local.date(), local.hour, local.minute) == (want, 10, 0)


def test_a_new_schedule_replaces_the_old_and_cancel_clears(owner):
    c, turn, uid = owner
    call(c, "propose_schedule_briefing", action="schedule", day="tomorrow", hour=10)
    agree(c, turn)
    call(c, "propose_schedule_briefing", action="schedule", day="tomorrow", hour=11)
    agree(c, turn)
    rows = pending(uid)
    assert len(rows) == 1
    assert datetime.fromtimestamp(rows[0]["fire_at"], ZoneInfo(get_settings().quiet_tz)).hour == 11
    p = call(c, "propose_schedule_briefing", action="cancel")
    assert p["summary"] == "Cancel the scheduled briefing call"
    agree(c, turn)
    assert pending(uid) == []
    assert call(c, "propose_schedule_briefing", action="cancel")["error"] == "nothing_scheduled"


def test_bad_times_are_refused(owner):
    c, _, _ = owner
    s = get_settings()
    quiet_hour = s.quiet_start_hour                                       # 22 by default
    assert call(c, "propose_schedule_briefing", action="schedule", day="tomorrow",
                hour=quiet_hour)["error"] == "quiet_hours"
    past = (datetime.now(ZoneInfo(s.quiet_tz)) - timedelta(hours=2)).hour
    r = call(c, "propose_schedule_briefing", action="schedule", day="today", hour=past)
    assert r["error"] in ("time_passed", "quiet_hours")
    assert call(c, "propose_schedule_briefing", action="schedule", day="tomorrow")["error"] == "invalid_input"
    assert call(c, "propose_schedule_briefing", action="schedule", hour=10)["error"] == "invalid_input"


def test_guests_cannot_schedule_calls(client):
    sid = "CA" + uuid.uuid4().hex
    guest = ToolContext(user_id=asyncio.run(db.guest_user(sid)), call_sid=sid, current_turn=lambda: 1,
                        current_text=lambda: "yes")
    assert call(guest, "propose_schedule_briefing", action="schedule", day="tomorrow",
                hour=10)["error"] == "owner_only"


def test_the_watcher_places_a_due_scheduled_call(client, app, owner):
    c, turn, uid = owner
    call(c, "propose_schedule_briefing", action="schedule", day="tomorrow", hour=10)
    agree(c, turn)

    def make_due(conn):
        with db.tx(conn):
            conn.execute("UPDATE scheduled_briefings SET fire_at=? WHERE user_id=?", (time.time() - 60, uid))
    asyncio.run(db.run(make_due))
    before = len(app.state.twilio.calls.created)
    res = client.post("/admin/alerts/check-now?force=true", headers=ADMIN).json()["results"]
    created = app.state.twilio.calls.created
    assert any(x.get("scheduled_briefing") == "placed" for x in res), res
    assert len(created) == before + 1 and created[-1]["to"] == OWNER
    job = created[-1]["url"].split("job=")[1]
    assert asyncio.run(db.get_job(job))["mode"] == "briefing"
    assert pending(uid) == []                                            # one shot
    client.post("/admin/alerts/check-now?force=true", headers=ADMIN)
    assert len(app.state.twilio.calls.created) == before + 1             # not placed twice


def test_a_paused_owner_is_not_called(client, app, owner):
    c, turn, uid = owner
    call(c, "propose_schedule_briefing", action="schedule", day="tomorrow", hour=10)
    agree(c, turn)
    call(c, "propose_pause_alerts", action="pause")
    agree(c, turn)

    def make_due(conn):
        with db.tx(conn):
            conn.execute("UPDATE scheduled_briefings SET fire_at=? WHERE user_id=?", (time.time() - 60, uid))
    asyncio.run(db.run(make_due))
    before = len(app.state.twilio.calls.created)
    client.post("/admin/alerts/check-now?force=true", headers=ADMIN)
    assert len(app.state.twilio.calls.created) == before                 # held
    assert len(pending(uid)) == 1                                        # still waiting, not lost
