"""G2: simulated earnings dates and a reminder call the day before. Written before the code."""
import asyncio
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from app import db
from app.agent.tools import ToolContext, run_tool
from app.market.mock import MockMarket
from app.worker.alert_watcher import alert_greeting, missed_summary

ADMIN = {"Authorization": "Bearer " + "a" * 32}
OWNER = "+12025550123"
m = MockMarket()


def call(c, name, **args):
    return asyncio.run(run_tool(c, name, args))


# ---------- the simulated calendar ----------

def test_earnings_dates_are_deterministic_weekday_and_upcoming():
    today = date(2026, 12, 22)
    e = m.earnings("NVDA", today=today)
    assert e == m.earnings("NVDA", today=today)                          # stable
    d = date.fromisoformat(e["date"])
    assert d.weekday() < 5 and 0 <= e["days_until"] <= 100
    assert d >= today and (d - today).days == e["days_until"]
    assert e["spoken"] and str(d.day) in e["spoken"]                     # "January 13"


def test_a_passed_date_rolls_to_the_next_quarter():
    today = date(2026, 12, 22)
    d = date.fromisoformat(m.earnings("AAPL", today=today)["date"])
    later = m.earnings("AAPL", today=d + timedelta(days=1))
    assert date.fromisoformat(later["date"]) > d


# ---------- the tools ----------

@pytest.fixture
def owner(client, owner_alert):
    uid = asyncio.run(db.owner_user(OWNER))
    sid = "CAearn" + uuid.uuid4().hex[:8]
    turn = {"n": 1}
    return ToolContext(user_id=uid, call_sid=sid, current_turn=lambda: turn["n"], can_call=True, is_owner=True,
                       current_text=lambda: "yes"), turn


def test_get_earnings_speaks_the_simulated_date(owner):
    c, _ = owner
    r = call(c, "get_earnings", symbol="nvidia")
    assert r["symbol"] == "NVDA" and r["data_mode"] == "simulated" and r["days_until"] >= 0
    assert call(c, "get_earnings", symbol="SPY")["error"] == "invalid_input"    # ETFs don't report


def test_reminder_needs_a_yes_then_fires_the_day_before(client, app, owner):
    c, turn = owner
    p = call(c, "propose_earnings_reminder", symbol="NVDA")
    assert p["status"] == "awaiting_caller_confirmation" and "day before" in p["summary"]
    turn["n"] += 1
    assert call(c, "confirm_pending")["status"] == "committed"
    kinds = {(a["symbol"], a["kind"]) for a in call(c, "list_alerts")["alerts"]}
    assert ("NVDA", "earnings") in kinds
    assert call(c, "propose_earnings_reminder", symbol="NVDA")["error"] == "already_set"

    e_date = date.fromisoformat(m.earnings("NVDA", today=datetime.now(timezone.utc).date())["date"])
    day_before = datetime(e_date.year, e_date.month, e_date.day, 15, 0, tzinfo=timezone.utc) - timedelta(days=1)
    far_before = day_before - timedelta(days=10)
    from app.worker.alert_watcher import check_once
    assert asyncio.run(check_once(app.state.twilio, force=True, now=far_before.timestamp())) is not None
    before = len(app.state.twilio.calls.created)
    asyncio.run(check_once(app.state.twilio, force=True, now=day_before.timestamp()))
    created = app.state.twilio.calls.created
    assert len(created) == before + 1 and created[-1]["to"] == OWNER
    aid = next(a["id"] for a in call(c, "list_alerts")["alerts"] if a["kind"] == "earnings")
    assert asyncio.run(db.alert_status(aid))["status"] == "calling"      # fires once, like a price alert


def test_earnings_greeting_and_missed_words():
    item = {"symbol": "NVDA", "kind": "earnings", "earnings_date": "2027-01-13", "days_until": 1,
            "change_pct": 0.5, "price": 132.0, "direction": "either", "threshold_pct": None, "target_price": None}
    g = alert_greeting({"alerts": [item]})
    assert "reports earnings tomorrow" in g and "earnings reminder" in g    # ticker spoken as a name
    assert "today," not in g                                             # no percent-move suffix
    assert "earnings" in missed_summary([item])
