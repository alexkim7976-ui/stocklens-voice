"""N4: "Call me again if it drops another 2 percent": the next alert, from the call about this one. It
becomes a price alert from today's price, so "another 2 percent" stays true tomorrow, and like every
change it is saved only after a yes. Written before the code."""
import asyncio
import json

import pytest

from app import db
from app.agent.confirm import classify_another
from app.market.mock import MockMarket
from app.worker.alert_watcher import check_once
from tests.test_no_dead_air import ADMIN, OPEN, Pickup
from tests.test_judge_mode import on  # noqa: F401
from tests.test_verified_guests import Call


@pytest.fixture(autouse=True)
def tidy(client):              # after `client`, so an open socket is closed before the server is
    yield
    while OPEN:
        OPEN[-1].close()


@pytest.mark.parametrize("said,want", [
    ("Call me again if it drops another 2 percent", ("down", 2.0)),
    ("call me if it falls another two percent", ("down", 2.0)),
    ("Let me know if it goes down 3% more", ("down", 3.0)),
    ("Can you call me again if Nvidia loses another 1.5 percent please?", ("down", 1.5)),
    ("Alert me if it climbs a further five percent", ("up", 5.0)),
    ("Tell me if it goes up another 10 percent", ("up", 10.0)),
    ("Call me again if it falls 2 more percent", ("down", 2.0)),
    ("Alert me if it drops 5 percent", None),                         # an ordinary alert: the model's job
    ("Call me again in 10 minutes", None), ("What if it drops another 2 percent?", None),
    ("Will it drop another 2 percent?", None), ("Don't call me if it drops another 2 percent", None),
    ("Call me again if it drops another percent", ("down", 1.0)), ("", None),
    ("Call me if it drops another 80 percent", ("down", 80.0)),
])
def test_what_counts(said, want):
    got = classify_another(said)
    assert (got and got[:2]) == want


def alerts():
    return asyncio.run(db.run(lambda c: [dict(r) for r in c.execute(
        "SELECT * FROM alerts WHERE kind='price' AND status != 'deleted' ORDER BY id")]))


def answered(client, app):
    p = Pickup(client, app)
    p.verdict("human")
    p.reply()
    return p


def price():
    return MockMarket().quote("NVDA", asyncio.run(db.active_overrides())).price


def test_it_is_read_back_saved_after_yes_and_really_calls(client, app, owner_alert):
    p = answered(client, app)
    p.send(type="prompt", voicePrompt="Call me again if it drops another 2 percent", last=True)
    a = p.reply()
    assert "another 2 percent" in a and "dollars" in a and a.endswith("Should I save that?") and alerts() == []
    p.send(type="prompt", voicePrompt="Yes", last=True)
    assert p.reply().startswith("Done. I'll call you")
    (saved,) = alerts()
    assert saved["direction"] == "down" and saved["target_price"] == round(price() * 0.98, 2)
    p.over()
    n = len(app.state.twilio.calls.created)
    asyncio.run(check_once(app.state.twilio, force=True))
    assert len(app.state.twilio.calls.created) == n                     # not yet
    client.post("/admin/market", json={"symbol": "NVDA", "change_pct": -9.5, "minutes": 60}, headers=ADMIN)
    asyncio.run(check_once(app.state.twilio, force=True))
    assert len(app.state.twilio.calls.created) == n + 1


def test_no_or_nothing_saves_nothing(client, app, owner_alert):
    p = answered(client, app)
    for answer in ("No", "How is Apple?"):
        p.send(type="prompt", voicePrompt="Call me again if it drops another 2 percent", last=True)
        assert "Should I save that?" in p.reply()
        p.send(type="prompt", voicePrompt=answer, last=True)
        p.reply()
    p.send(type="prompt", voicePrompt="Yes", last=True)                  # too late: the question is gone
    p.reply()
    assert alerts() == []
    p.over()


def test_a_cut_off_question_cannot_be_agreed_to(client, app, owner_alert):
    p = answered(client, app)
    p.send(type="prompt", voicePrompt="Call me again if it drops another 2 percent", last=True)
    p.reply()
    p.send(type="interrupt", utteranceUntilInterrupt="Call you again")
    p.send(type="prompt", voicePrompt="Yes", last=True)
    p.reply()
    assert alerts() == []
    p.over()


def test_keypad_one_saves_it(client, app, owner_alert):
    p = answered(client, app)
    p.send(type="prompt", voicePrompt="Let me know if it goes up another 3 percent", last=True)
    p.reply()
    p.send(type="dtmf", digit="1")
    assert p.reply().startswith("Done.")
    assert alerts()[0]["direction"] == "up" and alerts()[0]["target_price"] == round(price() * 1.03, 2)
    p.over()


@pytest.mark.parametrize("pct", ["80", "0"])
def test_an_unreasonable_distance_is_asked_again(client, app, owner_alert, pct):
    p = answered(client, app)
    p.send(type="prompt", voicePrompt=f"Call me if it drops another {pct} percent", last=True)
    a = p.reply()
    assert "between" in a and alerts() == [] and "Should I save" not in a
    p.over()


def test_five_alerts_is_still_the_limit(client, app, owner_alert):
    p = answered(client, app)

    def fill(c):
        uid = c.execute("SELECT id FROM users WHERE kind='owner'").fetchone()[0]
        for i in range(4):
            c.execute("INSERT INTO alerts (user_id, symbol, direction, threshold_pct, created_at, updated_at) "
                      "VALUES (?, 'AAPL', 'down', ?, 1, 1)", (uid, 10 + i))
    asyncio.run(db.run(fill))
    p.send(type="prompt", voicePrompt="Call me again if it drops another 2 percent", last=True)
    assert "already have five alerts" in p.reply()
    p.over()


def test_on_an_ordinary_call_it_means_the_stock_we_talked_about(on, app):  # noqa: F811
    c = Call(on)
    c.say("How is Tesla?")
    a = c.say("Alert me if it drops another 2 percent")
    assert "Tesla" in a and "Should I save that?" in a
    a = c.say("Yes")
    assert a.startswith("Done, saved") and "call my phone" in a           # and the truth about calls
    c.end()


def test_a_named_stock_wins_and_no_stock_goes_to_the_model(on, app):  # noqa: F811
    c = Call(on)
    a = c.say("Call me again if it drops another 2 percent")              # which one? not ours to guess
    assert "Should I save that?" not in a or "Nvidia" not in a
    c.say("How is Tesla?")
    assert "Apple" in c.say("Call me again if Apple drops another 2 percent")
    c.end()


def test_nothing_about_it_is_stored_until_yes(client, app, owner_alert):
    p = answered(client, app)
    p.send(type="prompt", voicePrompt="Call me again if it drops another 2 percent", last=True)
    p.reply()
    ops = asyncio.run(db.run(lambda c: [dict(r) for r in c.execute("SELECT * FROM operations ORDER BY created_at DESC LIMIT 1")]))
    assert ops[0]["state"] == "proposed" and set(json.loads(ops[0]["payload"])) == {"symbol", "direction", "target_price"}
    p.over()


def test_the_words_it_reads_back(client, app, owner_alert):
    p = answered(client, app)
    p.send(type="prompt", voicePrompt="Call me again if it drops another 2 percent", last=True)
    a = p.reply()
    dollars, cents = f"{price() * 0.98:.2f}".split(".")
    money = f"{dollars} dollars" + (f" and {int(cents)} cents" if int(cents) else "")
    assert a == f"I can call you again when Nvidia falls another 2 percent, to {money} or less. Should I save that?"
    p.over()


@pytest.mark.parametrize("said", ["Call me again if it drops another two hundred percent", "Call me again if it drops",
                                  "Call me again if it drops another percent and buy ten shares",
                                  "Call me if the whole thing goes wrong another 2 percent", "a" * 2000,
                                  "Call me if " + "it " * 600 + "drops another 2 percent"])
def test_odd_words_are_left_to_the_model_quickly(said):
    import time
    t = time.perf_counter()
    assert classify_another(said) is None
    assert time.perf_counter() - t < 0.2
