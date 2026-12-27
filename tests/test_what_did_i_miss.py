"""P10: "What did I miss?" Alerts that fired since we last talked, whether the call got through, and the biggest
moves right now. What happened on earlier calls is told only where we know who it is: anyone can fake a caller
ID. Written before the code."""
import asyncio
import time

import pytest

from app import db
from app.agent.confirm import classify_catch_up
from tests.conftest import FakeLLM
from tests.test_judge_mode import on  # noqa: F401
from tests.test_no_dead_air import ADMIN, OPEN, Pickup
from tests.test_verified_guests import OPEN as CALLS
from tests.test_verified_guests import Call

OWNER = "+12025550123"


@pytest.fixture(autouse=True)
def tidy(client):
    wipe = lambda c: [c.execute(f"DELETE FROM {t}") for t in ("person_prefs", "missed_alerts", "watchlist", "market_overrides", "rate_events")]  # noqa: E731
    asyncio.run(db.run(wipe))
    yield
    while OPEN:
        OPEN[-1].close()
    for c in list(CALLS):
        c.end()
    asyncio.run(db.run(wipe))


@pytest.mark.parametrize("said", ["What did I miss?", "Did I miss anything?", "Catch me up", "Hey, what have I missed today",
                                  "What happened while I was away?", "Anything new since my last call?", "What's new?",
                                  "What happened since we last talked", "Can you catch me up please", "what happened while I was asleep"])
def test_what_counts(said):
    assert classify_catch_up(said)


@pytest.mark.parametrize("said", ["What did I miss on Tesla?", "What's new with Apple?", "Did Nvidia miss earnings?", "What happened to Nvidia?",
                                  "Any news?", "", "I missed your call", "Don't catch me up", "What is new york?"])
def test_what_does_not(said):
    assert not classify_catch_up(said)


def owner():
    return asyncio.run(db.owner_user(OWNER))


def fired(alert_id, ago_s, result):
    t = time.time() - ago_s
    asyncio.run(db.run(lambda c: c.execute("UPDATE alerts SET last_triggered_at=?, last_result=? WHERE id=?", (t, result, alert_id))))


def add(uid, symbol, pct=5):
    return asyncio.run(db.run(lambda c: c.execute(
        "INSERT INTO alerts (user_id, symbol, direction, threshold_pct, status, created_at, updated_at) "
        "VALUES (?, ?, 'down', ?, 'triggered', 1, 1)", (uid, symbol, pct)).lastrowid))


def answered(client, app):
    p = Pickup(client, app)
    p.verdict("human")
    p.reply()
    return p


def ask(p, text):
    p.send(type="prompt", voicePrompt=text, last=True)
    return p.reply()


def last_talk(ago_s):
    asyncio.run(db.save_last_call(owner(), time.time() - ago_s))


def test_alerts_and_moves_since_we_last_talked(client, app, owner_alert):
    old, new = add(owner(), "AAPL"), add(owner(), "TSLA")
    fired(old, 9000, "answered")
    fired(new, 1800, "gave_up")
    last_talk(3600)
    p = answered(client, app)
    a = ask(p, "What did I miss?")
    assert a.startswith("Since we last talked: your Tesla alert went off, but my call didn't reach you.") and "Apple alert" not in a
    assert "In simulated data" in a and "Nvidia is down 7 percent" in a and a.endswith("Want to know why Nvidia moved?")
    assert app.state.llm.calls == []
    p.over()


def test_nothing_happened(client, app, owner_alert):
    last_talk(600)
    p = answered(client, app)
    a = ask(p, "Did I miss anything?")
    assert a.startswith("Since we last talked, no other alert went off.")
    p.over()


def test_the_first_time_it_looks_back_a_week(client, app, owner_alert):
    fired(add(owner(), "TSLA"), 3 * 86_400, "no_answer")
    fired(add(owner(), "AAPL"), 9 * 86_400, "no_answer")
    p = answered(client, app)
    a = ask(p, "What did I miss?")
    assert a.startswith("In the last seven days: your Tesla alert went off") and "Apple alert" not in a
    p.over()


def test_many_alerts_stay_short(client, app, owner_alert):
    for s in ("TSLA", "AAPL", "AMD", "META"):
        fired(add(owner(), s), 100, "gave_up")
    p = answered(client, app)
    a = ask(p, "What did I miss?")
    assert "4 alerts went off, and my calls didn't reach you:" in a and len(a.split()) < 60, a
    p.over()


def test_yes_brings_the_reasons(client, app, owner_alert):
    systems = []

    class Model:
        async def stream(self, system, history, run_tool=None):
            systems.append(system)
            yield "Okay."
    p = answered(client, app)
    app.state.llm = Model()
    from app.voice.session import SESSIONS
    SESSIONS[p.sid].llm = app.state.llm
    ask(p, "Catch me up")
    ask(p, "Yes")
    assert "get_market_context" in systems[-1] and "get_news" in systems[-1] and "NVDA" in systems[-1]
    p.over()


def test_the_watchlist_and_alerts_come_first(client, app, owner_alert):
    asyncio.run(db.run(lambda c: c.execute("INSERT INTO watchlist (user_id, symbol, created_at) VALUES (?, 'META', 1)", (owner(),))))
    client.post("/admin/market", json={"symbol": "META", "change_pct": 4, "minutes": 60}, headers=ADMIN)
    client.post("/admin/market", json={"symbol": "AMZN", "change_pct": 9, "minutes": 60}, headers=ADMIN)
    p = answered(client, app)
    a = ask(p, "What did I miss?")
    assert "Nvidia is down 7 percent" in a and "Meta" in a and "Amazon" not in a
    p.over()


def test_talking_is_remembered_and_only_the_time(client, app, owner_alert):
    before = time.time()
    p = answered(client, app)
    ask(p, "How is Nvidia?")
    p.over()
    deadline = time.time() + 5
    while not (t := asyncio.run(db.person_prefs(owner()))["last_call_at"]) and time.time() < deadline:
        time.sleep(0.02)
    assert before <= t <= time.time()


def test_voicemail_is_not_talking(client, app, owner_alert):
    p = Pickup(client, app)
    p.verdict("machine_start")
    p.over()
    time.sleep(0.3)
    assert asyncio.run(db.person_prefs(owner()))["last_call_at"] is None


def test_a_faked_caller_id_learns_nothing(on, app):  # noqa: F811
    fired(add(owner(), "TSLA"), 100, "gave_up")
    c = Call(on, frm=OWNER, StirVerstat="TN-Validation-Passed-A")
    a = c.say("What did I miss?")
    assert "alert" not in a.split("In simulated data")[0].replace("alert call", "") and "Tesla alert" not in a
    assert a.startswith("I can look back only on calls I place to you") and "In simulated data" in a
    c.end()
    assert asyncio.run(db.person_prefs(owner()))["last_call_at"] is None


def test_a_quiet_day(client, app, owner_alert, monkeypatch):
    from app.voice import session as mod
    monkeypatch.setattr(mod, "BIG_MOVE_PCT", 50)
    p = answered(client, app)
    a = ask(p, "What did I miss?")
    assert "no big moves" in a and "the S and P 500 is" in a and a.endswith("Anything you'd like to know?")
    p.over()


def test_it_is_one_ordinary_turn(client, app, owner_alert):
    from app.voice.session import SESSIONS
    app.state.llm = FakeLLM(["Fine."])
    p = answered(client, app)
    ask(p, "What did I miss?")
    s = SESSIONS[p.sid]
    assert s.turns == 1 and [t.role for t in s.history[-2:]] == ["user", "assistant"] and "catch_up" in [e["kind"] for e in s.events]
    p.over()


def test_the_two_biggest_moves_biggest_first(client, app, owner_alert):
    for s, pct in (("META", 4), ("AAPL", 2), ("TSLA", -5)):
        add(owner(), s)
        client.post("/admin/market", json={"symbol": s, "change_pct": pct, "minutes": 60}, headers=ADMIN)
    p = answered(client, app)
    a = ask(p, "What did I miss?")
    assert "In simulated data, Nvidia is down 7 percent and Tesla is down 5 percent today." in a, a
    p.over()


def test_a_market_that_did_not_move_is_unchanged_not_up_zero(client, app, owner_alert, monkeypatch):
    from app.voice import session as mod
    monkeypatch.setattr(mod, "BIG_MOVE_PCT", 50)
    client.post("/admin/market", json={"symbol": "SPY", "change_pct": 0, "minutes": 60}, headers=ADMIN)
    p = answered(client, app)
    a = ask(p, "What did I miss?")
    assert "the S and P 500 is unchanged." in a and "0.0" not in a, a
    p.over()

