"""Call dashboard: numbers the server already records, shown to the admin. Written before the code."""
import asyncio
import re
import time

from app import db
from app.dashboard import summarize

ADMIN = {"Authorization": "Bearer " + "a" * 32}
NOW = 1_800_000_000.0


def row(sid, created=NOW - 600, ended=NOW - 540, direction="inbound", mode="inbound", turns=4, interrupts=1,
        p50=900.0, p95=1500.0, reason="caller_hangup"):
    return {"call_sid": sid, "direction": direction, "mode": mode, "created_at": created, "ended_at": ended,
            "turns": turns, "interrupts": interrupts, "p50_first_token_ms": p50, "p95_first_token_ms": p95,
            "end_reason": reason}


# ---------- pure summary ----------

def test_summary_counts_and_latency():
    rows = [row("CA" + "1" * 26 + "aaaaaa", p50=800.0, p95=1000.0),
            row("CA" + "2" * 26 + "bbbbbb", p50=1200.0, p95=2600.0, direction="outbound", mode="alert",
                reason="time_limit", turns=6, interrupts=0),
            row("CA" + "3" * 26 + "cccccc", p50=None, p95=None, turns=0, interrupts=0),     # hung up at once
            row("CA" + "4" * 26 + "dddddd", ended=None, p50=None, p95=None, reason=None, turns=0, interrupts=0)]
    s = summarize(rows, {"armed": 2, "triggered": 1}, NOW, days=7)
    assert s["totals"] == {"calls": 4, "live": 1, "inbound": 3, "outbound": 1, "turns": 10, "interrupts": 1}
    assert s["latency"] == {"median_p50_ms": 1000.0, "worst_p95_ms": 2600.0, "measured_calls": 2, "target_ms": 3000}
    assert s["end_reasons"] == {"caller_hangup": 2, "time_limit": 1}
    assert s["modes"] == {"inbound": 3, "alert": 1}
    assert s["alerts"] == {"armed": 2, "triggered": 1}
    assert s["window_days"] == 7 and s["generated_at"] == NOW


def test_summary_of_nothing_has_no_made_up_numbers():
    s = summarize([], {}, NOW, days=7)
    assert s["totals"]["calls"] == 0 and s["recent"] == []
    assert s["latency"]["median_p50_ms"] is None and s["latency"]["worst_p95_ms"] is None


def test_recent_calls_are_newest_first_with_duration_and_masked_ids():
    rows = [row("CA" + "1" * 26 + "aaaaaa", created=NOW - 900, ended=NOW - 870),
            row("CA" + "2" * 26 + "bbbbbb", created=NOW - 100, ended=None, reason=None)]
    recent = summarize(rows, {}, NOW, days=7)["recent"]
    assert [r["id"] for r in recent] == ["…bbbbbb", "…aaaaaa"]
    assert recent[1]["duration_s"] == 30 and recent[0]["duration_s"] is None and recent[0]["live"] is True
    assert set(recent[0]) == {"id", "started_at", "direction", "mode", "duration_s", "turns", "interrupts",
                              "p50_ms", "p95_ms", "end_reason", "live"}


def test_a_call_that_never_closed_is_not_shown_as_live_forever():
    rows = [row("CA" + "5" * 26 + "eeeeee", created=NOW - 3600, ended=None, p50=None, p95=None, reason=None, turns=0)]
    s = summarize(rows, {}, NOW, days=7)
    assert s["totals"]["live"] == 0
    assert s["recent"][0]["live"] is False and s["recent"][0]["end_reason"] == "not_closed"


def test_recent_list_is_capped():
    rows = [row(f"CA{i:032d}", created=NOW - i) for i in range(80)]
    s = summarize(rows, {}, NOW, days=7, recent=50)
    assert len(s["recent"]) == 50 and s["totals"]["calls"] == 80


# ---------- endpoints ----------

def test_stats_need_the_admin_token(client):
    assert client.get("/admin/stats").status_code == 401
    assert client.get("/admin/stats", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_stats_reflect_finished_calls_and_never_leak_ids_or_phones(client):
    before = client.get("/admin/stats", headers=ADMIN).json()["totals"]["calls"]
    sid = "CAdash" + "9" * 22 + "zzzzzz"

    async def go():
        await db.register_call(sid, "inbound", "inbound")
        await db.finish_call(sid, 5, 2, 700.0, 1900.0, "caller_hangup")
    asyncio.run(go())
    r = client.get("/admin/stats", headers=ADMIN)
    body = r.json()
    assert r.headers["cache-control"] == "no-store"
    assert body["totals"]["calls"] == before + 1
    mine = next(c for c in body["recent"] if c["id"] == "…zzzzzz")
    assert (mine["turns"], mine["interrupts"], mine["p50_ms"], mine["p95_ms"]) == (5, 2, 700.0, 1900.0)
    assert sid not in r.text and "+1202" not in r.text


def test_old_calls_fall_out_of_the_window(client):
    sid = "CAold" + "8" * 23 + "oldold"

    def backdate(conn):
        with db.tx(conn):
            for t in ("call_events", "calls"):                 # the list shows 50 calls, and other tests make many
                conn.execute(f"DELETE FROM {t}")
            conn.execute("INSERT OR IGNORE INTO calls (call_sid, direction, mode, created_at) VALUES (?, 'inbound', "
                         "'inbound', ?)", (sid, time.time() - 9 * 86_400))
    asyncio.run(db.run(backdate))
    week = client.get("/admin/stats?days=7", headers=ADMIN).json()
    month = client.get("/admin/stats?days=30", headers=ADMIN).json()
    assert all(c["id"] != "…oldold" for c in week["recent"])
    assert any(c["id"] == "…oldold" for c in month["recent"])


def test_window_is_validated(client):
    for bad in ("0", "31", "-1", "abc"):
        assert client.get(f"/admin/stats?days={bad}", headers=ADMIN).status_code == 422


def test_dashboard_page_holds_no_data_and_no_secrets(client):
    r = client.get("/admin/dashboard")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "a" * 32 not in r.text and "CA" + "0" * 10 not in r.text
    nonce = re.search(r"script-src 'nonce-([A-Za-z0-9_-]{16,})'", r.headers["content-security-policy"]).group(1)
    assert f'<script nonce="{nonce}">' in r.text
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store" and r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert client.get("/admin/dashboard").headers["content-security-policy"] != r.headers["content-security-policy"]
    assert "innerHTML" not in r.text            # values are written as text, never as markup
