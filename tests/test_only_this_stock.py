"""N3: the first thing anyone asks is "is it just this stock, or everything?". The alert says so by
itself, from the numbers alone: no causes, no advice. Written before the code."""
import asyncio
import re

import pytest

from app import db
from app.worker.alert_watcher import alert_greeting, check_once, market_words
from tests.conftest import post_signed
from tests.test_no_dead_air import ADMIN, OPEN, Pickup


@pytest.fixture(autouse=True)
def tidy(client):              # after `client`, so an open socket is closed before the server is
    yield
    while OPEN:
        OPEN[-1].close()


@pytest.mark.parametrize("stock,market,want", [
    (-6.2, -0.2, "That's mostly this stock: the S and P 500 is down only 0.2%."),
    (-6.2, 0.4, "That's this stock, not the market: the S and P 500 is up 0.4%."),
    (6.2, -0.4, "That's this stock, not the market: the S and P 500 is down 0.4%."),
    (-6.2, 0.0, "That's this stock, not the market: the S and P 500 is unchanged."),
    (-6.2, -4.0, "The whole market is down too: the S and P 500 is down 4.0%."),
    (5.0, 2.5, "The whole market is up too: the S and P 500 is up 2.5%."),
    (-6.0, -2.0, "The market is down as well, but less: the S and P 500 is down 2.0%."),
    (-2.0, -3.0, "The whole market is down too: the S and P 500 is down 3.0%."),
    (0.0, -1.0, "The S and P 500 is down 1.0%."),
])
def test_the_words_follow_the_numbers(stock, market, want):
    assert market_words([{"symbol": "NVDA", "change_pct": stock, "market_pct": market}]) == want


def test_edges_are_consistent():
    def w(s, m):
        return market_words([{"symbol": "NVDA", "change_pct": s, "market_pct": m}])
    assert "whole market" in w(-4.0, -2.0) and "less" in w(-4.0, -1.99) and "less" in w(-4.0, -1.0) and "only" in w(-4.0, -0.99)


def test_kinds_that_say_it_already_or_have_nothing_to_compare():
    a = {"symbol": "NVDA", "change_pct": -6.2, "market_pct": -0.2}
    assert market_words([{**a, "kind": "relative"}]) == "" and market_words([{**a, "earnings_date": "2026-12-28"}]) == ""
    assert market_words([{"symbol": "NVDA", "change_pct": -6.2}]) == "" and market_words([]) == ""   # an older saved alert
    two = [a, {**a, "symbol": "AAPL", "change_pct": -5}]
    assert market_words(two) == "The S and P 500 is down 0.2%."


def test_it_never_states_a_cause_or_advice():
    for s in (-9, -3, 3, 9):
        for m in (-5, -1, 0, 1, 5):
            t = market_words([{"symbol": "NVDA", "change_pct": s, "market_pct": m}])
            assert not re.search(r"because|due to|caused|so you|should|buy|sell|expect|will", t, re.I), t


def test_the_real_alert_carries_the_market_of_that_moment(client, app, owner_alert):
    client.post("/admin/market", json={"symbol": "NVDA", "change_pct": -7, "minutes": 60}, headers=ADMIN)
    from app.worker.alert_watcher import market
    spy = market.quote("SPY", asyncio.run(db.active_overrides())).change_pct
    asyncio.run(check_once(app.state.twilio, force=True))
    job = app.state.twilio.calls.created[-1]["url"].split("job=")[1]
    ctx = asyncio.run(db.get_job(job))["context"]
    assert ctx["alerts"][0]["market_pct"] == spy
    assert "S and P 500" in alert_greeting(ctx)


def test_the_news_cannot_be_cut_off_but_the_rest_can(client, app, owner_alert):
    """"Hello?" must not cut off why we called. The longer rest must give way like any reply."""
    p = Pickup(client, app)
    p.verdict("human")
    first, second = p.ws.receive_json(), p.ws.receive_json()
    assert first["interruptible"] is False and first["last"] is False
    assert "safe words" in first["token"] and "Nvidia is down 7 percent today, past your 5 percent alert." in first["token"]
    assert len(first["token"].split()) <= 30
    assert second["last"] is True and second.get("interruptible", True) is True
    assert "S and P 500" in second["token"] and second["token"].endswith("Want the details?")
    p.over()


def test_yes_to_the_details_brings_the_market_and_the_news(client, app, owner_alert):
    systems = []

    class Model:
        async def stream(self, system, history, run_tool=None):
            systems.append(system)
            yield "Okay."
    p = Pickup(client, app, connect=False)
    app.state.llm = Model()
    p.connect()
    p.verdict("human")
    p.reply()
    p.send(type="prompt", voicePrompt="Yes", last=True)
    p.reply()
    assert "get_market_context" in systems[-1] and "get_news" in systems[-1]
    p.over()


def test_a_call_back_says_it_with_todays_numbers():
    g = alert_greeting({"callback": True, "alerts": [{"symbol": "NVDA", "change_pct": -3.0, "market_pct": -2.8, "threshold_pct": 5}]})
    assert "calling back" in g and "The whole market is down too" in g
