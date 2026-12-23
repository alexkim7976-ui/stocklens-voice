"""F6: "Don't call me today" / "Pause my Nvidia alert for 2 hours". A write (propose, yes, commit).
The watcher and the morning briefing honor it. Written before the code."""
import asyncio
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app import db
from app.agent import confirm
from app.agent.tools import ToolContext, run_tool
from app.config import get_settings
from app.worker import briefing

OWNER = "+12025550123"


@pytest.fixture
def owner(app, client, owner_alert):
    sid = "CApause" + str(time.time_ns())
    uid = asyncio.run(db.owner_user(OWNER))
    turn = {"n": 1}

    def clean(conn):
        with db.tx(conn):
            conn.execute("UPDATE users SET calls_paused_until=NULL")
    asyncio.run(db.run(clean))
    c = ToolContext(user_id=uid, call_sid=sid, current_turn=lambda: turn["n"], can_call=True, is_owner=True,
                    current_text=lambda: "yes")
    yield c, turn, owner_alert
    asyncio.run(db.run(clean))             # later tests expect the owner's calls on


def call(c, name, **args):
    return asyncio.run(run_tool(c, name, args))


def agree(c, turn):
    turn["n"] += 1
    return call(c, "confirm_pending")


def watched(now=None):
    return [a["id"] for a in asyncio.run(db.alerts_to_watch(now))]


def test_pause_one_stock_for_two_hours(owner):
    c, turn, aid = owner
    p = call(c, "propose_pause_alerts", action="pause", symbol="nvidia", hours=2)
    assert p["summary"] == "Pause NVDA alert calls for 2 hours"
    assert watched() == [aid]                                         # nothing changes before the yes
    assert agree(c, turn)["status"] == "committed"
    assert watched() == []
    assert watched(time.time() + 2 * 3600 + 5) == [aid]               # back after the pause


def test_pause_everything_for_the_rest_of_today(owner):
    c, turn, aid = owner
    p = call(c, "propose_pause_alerts", action="pause")
    assert p["summary"] == "Pause all alert and briefing calls for the rest of today"
    agree(c, turn)
    tz = get_settings().quiet_tz
    local = datetime.now(ZoneInfo(tz))
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() + 86400
    assert watched() == [] and watched(midnight + 5) == [aid]
    assert asyncio.run(db.calls_paused(OWNER, time.time())) is True
    assert asyncio.run(db.calls_paused(OWNER, midnight + 5)) is False


def test_resume_clears_pauses(owner):
    c, turn, aid = owner
    call(c, "propose_pause_alerts", action="pause")
    agree(c, turn)
    call(c, "propose_pause_alerts", action="pause", symbol="NVDA", hours=3)
    agree(c, turn)
    p = call(c, "propose_pause_alerts", action="resume")
    assert p["summary"] == "Resume all alert and briefing calls"
    agree(c, turn)
    assert watched() == [aid]


def test_pause_input_is_checked(owner):
    c, _, _ = owner
    assert call(c, "propose_pause_alerts", action="pause", hours=0.1)["error"] == "invalid_input"
    assert call(c, "propose_pause_alerts", action="pause", hours=30)["error"] == "invalid_input"
    assert call(c, "propose_pause_alerts", action="sleep")["error"] == "invalid_input"
    assert call(c, "propose_pause_alerts", action="pause", symbol="AAPL")["error"] == "no_alert_for_symbol"


def test_the_briefing_waits_while_calls_are_paused(owner, monkeypatch, app):
    c, turn, _ = owner
    call(c, "propose_pause_alerts", action="pause")
    agree(c, turn)
    s = get_settings()
    monkeypatch.setattr(s, "briefing_enabled", True)
    monkeypatch.setattr(briefing, "in_briefing_window", lambda *a: True)
    assert asyncio.run(briefing.maybe_call(app.state.twilio)) == {"briefing": "paused"}


def test_spoken_words_for_a_pause():
    p = '{"action": "pause", "symbol": "NVDA", "until": 1, "label": "for 2 hours"}'
    assert confirm.describe("pause_alerts", p, True) == "Done. No NVDA alert calls for 2 hours."
    assert confirm.describe("pause_alerts", '{"action": "resume", "symbol": null, "until": null, "label": ""}',
                            True) == "Done. Alert and briefing calls are back on."
