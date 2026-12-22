"""F1: demo buttons on the dashboard. One admin request runs the whole alert demo (market event,
re-arm, watcher pass), so a demo needs no script. Written before the code."""
import asyncio
import re

from app import db
from app.dashboard import PAGE

ADMIN = {"Authorization": "Bearer " + "a" * 32}
OWNER = "+12025550123"


def calls(app):
    return app.state.twilio.calls.created


def demo(client, **body):
    return client.post("/admin/demo/alert", json=body, headers=ADMIN)


def test_demo_alert_needs_the_admin_token(client):
    assert client.post("/admin/demo/alert", json={"symbol": "NVDA", "change_pct": -6.2}).status_code == 401


def test_one_press_fires_the_owner_alert(client, app, owner_alert):
    r = demo(client, symbol="nvidia", change_pct=-6.2)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["symbol"] == "NVDA" and body["alert_created"] is False
    assert len(calls(app)) == 1 and calls(app)[0]["to"] == OWNER
    assert asyncio.run(db.active_overrides())["NVDA"] == -6.2
    assert any(x.get("alerts") == [owner_alert] for x in body["results"])


def test_the_demo_repeats_after_the_alert_fired(client, app, owner_alert):
    demo(client, symbol="NVDA", change_pct=-6.2)

    def fired(conn):
        with db.tx(conn):
            conn.execute("UPDATE alerts SET status='triggered', last_triggered_at=? WHERE id=?",
                         (9e9, owner_alert))
    asyncio.run(db.run(fired))
    demo(client, symbol="NVDA", change_pct=-6.2)
    assert len(calls(app)) == 2


def test_a_missing_owner_alert_is_created_for_the_demo(client, app, owner_alert):
    body = demo(client, symbol="AAPL", change_pct=4.3).json()
    assert body["alert_created"] is True and len(calls(app)) == 1
    uid = asyncio.run(db.owner_user(OWNER))
    aapl = [a for a in asyncio.run(db.list_alerts(uid)) if a["symbol"] == "AAPL"]
    assert [(a["direction"], a["threshold_pct"]) for a in aapl] == [("up", 4.0)]


def test_demo_input_is_checked(client, owner_alert):
    assert demo(client, symbol="ZZZZ", change_pct=-6).status_code == 400
    assert demo(client, symbol="SPY", change_pct=-6).status_code == 400        # stocks only
    assert demo(client, symbol="NVDA", change_pct=0.5).status_code == 400      # too small to fire anything
    assert demo(client, symbol="NVDA", change_pct=-31).status_code == 400


def test_dashboard_has_the_demo_buttons_and_no_inline_handlers():
    for ident in ("demo-alert", "demo-briefing", "demo-test-call", "demo-clear", "demo-symbol", "demo-move"):
        assert f'id="{ident}"' in PAGE
    assert not re.search(r"\son[a-z]+=", PAGE)                      # CSP: no inline event handlers
    assert "/admin/demo/alert" in PAGE and "/admin/briefing/call-now" in PAGE and "/admin/call" in PAGE
    assert "real phone call" in PAGE                                 # buttons that dial say so first
