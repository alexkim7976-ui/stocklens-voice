"""G8: a public /status page with aggregates only: no token, no phone numbers, no call ids.
Written before the code."""
import asyncio

import pytest

from app import db, status

ADMIN_TOKEN = "a" * 32


@pytest.fixture(autouse=True)
def fresh():
    status._cache.clear()


def test_status_json_has_aggregates_only(client):
    sid = "CAstatus" + "0" * 24
    asyncio.run(db.register_call(sid, "inbound", "inbound"))
    asyncio.run(db.finish_call(sid, 4, 1, 900.0, 1500.0, "caller_hangup"))
    r = client.get("/status.json")
    assert r.status_code == 200
    d = r.json()
    assert d["service"] == "ok" and d["data_mode"] == "simulated"
    assert set(d) == {"service", "commit", "started_at", "calls_24h", "median_first_words_ms", "data_mode"}
    assert d["calls_24h"] >= 1 and d["median_first_words_ms"] is not None
    body = r.text
    assert ADMIN_TOKEN not in body and "+1202" not in body and sid not in body


def test_status_page_is_public_and_clean(client):
    r = client.get("/status")
    assert r.status_code == 200 and "simulated" in r.text
    assert "nonce-" in r.headers["content-security-policy"]
    assert ADMIN_TOKEN not in r.text and "+1202" not in r.text


def test_a_burst_of_visitors_reads_the_database_once(client, monkeypatch):
    reads = []

    async def counted(since, limit=5000):
        reads.append(1)
        return []
    monkeypatch.setattr(db, "calls_since", counted)
    for _ in range(5):
        client.get("/status.json")
    assert len(reads) == 1
