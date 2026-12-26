"""Price-level alerts ("Alert me if Nvidia goes above 150 dollars"). Written before the code.

A price alert fires once when the price reaches the target, then stays 'triggered' (it is not
re-armed each day, or it would call every day the price stays past the target). Percent-move
alerts keep their daily behaviour."""
import asyncio
import uuid

import pytest

from app import db
from app.agent import confirm
from app.agent.tools import ToolContext, run_tool
from app.market.mock import BASE
from app.worker.alert_watcher import alert_greeting, alert_note, check_once, condition_met
from tests.conftest import post_signed

ADMIN = {"Authorization": "Bearer " + "a" * 32}
OWNER = "+12025550123"
ACCOUNT = "AC" + "0" * 32


@pytest.fixture
def ctx(app, client):
    sid = "CA" + uuid.uuid4().hex
    uid = asyncio.run(db.guest_user(sid))
    turn = {"n": 1}
    return ToolContext(user_id=uid, call_sid=sid, current_turn=lambda: turn["n"], current_text=lambda: "yes"), turn


def call(c, name, **args):
    return asyncio.run(run_tool(c, name, args))


# ---------- the tool ----------

def test_price_alert_is_proposed_then_saved(ctx):
    c, turn = ctx
    p = call(c, "propose_alert", symbol="NVDA", direction="up", target_price_usd=150)
    assert p["status"] == "awaiting_caller_confirmation"
    assert "NVDA reaches $150.00 or more" in p["summary"]
    turn["n"] = 2
    assert call(c, "confirm_pending")["status"] == "committed"
    a = call(c, "list_alerts")["alerts"]
    assert len(a) == 1 and a[0]["kind"] == "price" and a[0]["target_price"] == 150 and a[0]["threshold_pct"] is None


def test_price_alert_down():
    p = confirm.describe("create_alert", '{"symbol": "AAPL", "direction": "down", "target_price": 190.5}', True)
    assert p == "Done. I'll call you when AAPL falls to $190.50 or less."
    s = confirm.pending_summary("create_alert", '{"symbol": "AAPL", "direction": "down", "target_price": 190.5}')
    assert "AAPL falling to 190.50 dollars" in s


@pytest.mark.parametrize("args, why", [
    ({"direction": "up"}, "neither"),
    ({"direction": "up", "threshold_pct": 5, "target_price_usd": 150}, "both"),
    ({"direction": "either", "target_price_usd": 150}, "either"),
    ({"direction": "up", "target_price_usd": 0}, "zero"),
    ({"direction": "up", "target_price_usd": -3}, "negative"),
    ({"direction": "up", "target_price_usd": 10_000_000}, "absurd"),
])
def test_invalid_price_alerts(ctx, args, why):
    c, _ = ctx
    assert call(c, "propose_alert", symbol="NVDA", **args)["error"] == "invalid_input", why


def test_a_target_already_passed_is_not_saved_and_says_the_price(ctx):
    c, _ = ctx
    price = BASE["NVDA"]
    r = call(c, "propose_alert", symbol="NVDA", direction="up", target_price_usd=round(price * 0.5, 2))
    assert r["error"] == "already_past" and r["current_price_usd"] > 0
    r = call(c, "propose_alert", symbol="NVDA", direction="down", target_price_usd=round(price * 2, 2))
    assert r["error"] == "already_past"
    assert call(c, "list_alerts")["alerts"] == []


def test_percent_alerts_still_work_and_say_their_kind(ctx):
    c, turn = ctx
    call(c, "propose_alert", symbol="NVDA", direction="down", threshold_pct=5)
    turn["n"] = 2
    call(c, "confirm_pending")
    a = call(c, "list_alerts")["alerts"][0]
    assert a["kind"] == "pct" and a["threshold_pct"] == 5 and a["target_price"] is None


# ---------- rules ----------

def test_condition_for_price_alerts():
    assert condition_met("up", None, 0.0, price=150.0, target_price=150.0)
    assert not condition_met("up", None, 9.0, price=149.99, target_price=150.0)
    assert condition_met("down", None, 0.0, price=120.0, target_price=125.0)
    assert not condition_met("down", None, -9.0, price=125.01, target_price=125.0)
    assert condition_met("down", 5, -6.0) and not condition_met("down", 5, -4.0)        # percent: unchanged


def test_greeting_and_note_for_a_price_alert():
    ctx = {"alerts": [{"id": 1, "symbol": "NVDA", "direction": "up", "threshold_pct": None, "kind": "price",
                       "target_price": 140.0, "change_pct": 8.0, "price": 142.34}]}
    g = alert_greeting(ctx)
    assert "Nvidia is at 142 dollars and 34 cents, past your alert at 140 dollars." in g
    assert "simulated" in g and g.endswith("?") and "$" not in g
    assert "price alert at $140.00" in alert_note(ctx)


# ---------- the full loop ----------

def _owner_price_alert(direction, target):
    async def go():
        def q(conn):
            with db.tx(conn):
                conn.execute("UPDATE alerts SET status='deleted'")
                conn.execute("DELETE FROM market_overrides")
                conn.execute("DELETE FROM rate_events WHERE key='outbound:global'")
        await db.run(q)
        uid = await db.owner_user(OWNER)

        def ins(conn):
            with db.tx(conn):
                return conn.execute("INSERT INTO alerts (user_id, symbol, direction, threshold_pct, kind, target_price, "
                                    "created_at, updated_at) VALUES (?, 'NVDA', ?, NULL, 'price', ?, 1, 1)",
                                    (uid, direction, target)).lastrowid
        return await db.run(ins)
    return asyncio.run(go())


def test_price_alert_calls_once_and_is_not_rearmed_the_next_day(client, app):
    aid = _owner_price_alert("up", round(BASE["NVDA"] * 1.06, 2))
    client.post("/admin/alerts/check-now?force=true", headers=ADMIN)
    assert app.state.twilio.calls.created == []                          # simulated moves stay within 2.5%
    client.post("/admin/market", json={"symbol": "NVDA", "change_pct": 8, "minutes": 30}, headers=ADMIN)
    client.post("/admin/alerts/check-now?force=true", headers=ADMIN)
    created = app.state.twilio.calls.created
    assert len(created) == 1
    job = created[0]["url"].split("job=")[1]
    twiml = post_signed(client, "/voice/outbound-answer", {"CallSid": "CAprice1", "AccountSid": ACCOUNT, "AnsweredBy": "human"},
                        f"job={job}").text
    assert "past your alert at " in twiml and " cents" in twiml
    post_signed(client, "/voice/status", {"CallSid": "CAprice1", "CallStatus": "completed"}, f"job={job}")
    assert asyncio.run(db.alert_status(aid))["status"] == "triggered"
    asyncio.run(check_once(app.state.twilio, force=True, now=__import__("time").time() + 2 * 86_400))
    assert asyncio.run(db.alert_status(aid))["status"] == "triggered"   # not re-armed
    assert len(app.state.twilio.calls.created) == 1


def test_reset_rearms_a_fired_price_alert_for_the_demo(client, app):
    aid = _owner_price_alert("down", round(BASE["NVDA"] * 0.94, 2))
    def fire(conn):
        with db.tx(conn):
            conn.execute("UPDATE alerts SET status='triggered' WHERE id=?", (aid,))
    asyncio.run(db.run(fire))
    r = client.post("/admin/alerts/reset", json={"alert_id": aid}, headers=ADMIN)
    assert aid in r.json()["reset"] and asyncio.run(db.alert_status(aid))["status"] == "armed"


def test_migration_keeps_existing_percent_alerts(client):
    def q(conn):
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(alerts)")}
        return cols
    cols = asyncio.run(db.run(q))
    assert {"kind", "target_price", "attempts", "next_attempt_at", "last_result"} <= cols
