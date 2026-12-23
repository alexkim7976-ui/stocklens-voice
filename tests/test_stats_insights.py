"""G10: the dashboard shows what it already knows: today's remaining call budget, prefetch hits,
and interruptions per day. Written before the code."""
import asyncio
import time

from app import db
from app.dashboard import PAGE, summarize

ADMIN = {"Authorization": "Bearer " + "a" * 32}
NOW = 1_800_000_000.0
DAY = 86_400


def row(sid, created, turns=4, interrupts=1, prefetch=None):
    return {"call_sid": sid, "direction": "inbound", "mode": "inbound", "created_at": created,
            "ended_at": created + 60, "turns": turns, "interrupts": interrupts, "p50_first_token_ms": 900.0,
            "p95_first_token_ms": 1500.0, "end_reason": "caller_hangup", "prefetch_hits": prefetch}


def test_summary_adds_prefetch_and_a_daily_trend():
    rows = [row("CA1" + "a" * 29, NOW - 600, turns=10, interrupts=2, prefetch=3),
            row("CA2" + "b" * 29, NOW - 700, prefetch=None),
            row("CA3" + "c" * 29, NOW - DAY - 600, turns=5, interrupts=0, prefetch=1)]
    s = summarize(rows, {}, NOW, days=7)
    assert s["prefetch_hits"] == 4
    assert len(s["trend"]) == 2 and s["trend"][-1]["calls"] == 2         # oldest day first
    today = s["trend"][-1]
    assert today["interrupts_per_100_turns"] == round(100 * 3 / 14)


def test_finish_call_stores_prefetch_hits(client):
    sid = "CAins" + "0" * 27
    asyncio.run(db.register_call(sid, "inbound", "inbound"))
    asyncio.run(db.finish_call(sid, 4, 1, 900.0, 1500.0, "caller_hangup", prefetch_hits=5))
    rows = asyncio.run(db.calls_since(time.time() - 60))
    mine = next(r for r in rows if r["call_sid"] == sid)
    assert mine["prefetch_hits"] == 5


def test_stats_endpoint_reports_todays_limits(client):
    d = client.get("/admin/stats", headers=ADMIN).json()
    lim = d["limits"]
    assert lim["outbound_max"] == 20 and lim["inbound_max"] == 150
    assert 0 <= lim["outbound_used"] <= lim["outbound_max"]
    assert isinstance(d["prefetch_hits"], int) and isinstance(d["trend"], list)


def test_dashboard_page_has_the_usage_panel():
    assert 'id="usage"' in PAGE and "Today's call budget" in PAGE
