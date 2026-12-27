"""L2: "Call me back in 10 minutes" on an alert call. The person asked for it on the line, so it needs no
second question, but it is still one call, to the same phone, within every limit. Written first."""
import asyncio
import json
import time
import uuid

import pytest

from app import db
from app.agent.confirm import classify_call_later
from app.config import get_settings
from app.worker.alert_watcher import OWNER_ON_LINE, check_once
from tests.conftest import ACCOUNT, post_signed
from tests.test_judge_mode import ME, on, tour, watch  # noqa: F401  (on is a fixture)
from tests.test_no_dead_air import OPEN, Pickup, status_of
from tests.test_verified_guests import Call

ADMIN = {"Authorization": "Bearer " + "a" * 32}


@pytest.fixture(autouse=True)
def tidy(client):
    asyncio.run(db.run(lambda c: (c.execute("DELETE FROM callbacks"), c.execute("DELETE FROM rate_events"))))
    yield
    while OPEN:
        OPEN[-1].close()
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM callbacks")))


@pytest.mark.parametrize("said,minutes", [
    ("Call me back in 10 minutes", 10), ("call me back later", 10), ("I'm busy, call me back", 10),
    ("Can you call me again in half an hour?", 30), ("Sorry, I'm driving. Please call me back in an hour.", 60),
    ("remind me in twenty minutes", 20), ("Not now, call me in 15 minutes please", 15), ("call back in two hours", 120),
    ("Call me later", 10), ("call me back in a few minutes", 5), ("call me back in forty five minutes", 45),
    ("Don't call me back", None), ("Stop calling me", None), ("Call me when Nvidia drops 5 percent", None),
    ("I'll call you back in ten minutes", None), ("Leave a message and we'll call you back later", None),
    ("Call me tomorrow at 8", None), ("call me", None), ("Why did you call me?", None), ("", None),
    ("call me back in 10 minutes and buy Nvidia", None), ("call me back in five hours", 300),
])
def test_what_counts_as_asking(said, minutes):
    assert classify_call_later(said) == minutes


def due():
    return asyncio.run(db.run(lambda c: [dict(r) for r in c.execute("SELECT * FROM callbacks")]))


def answered(client, app):
    p = Pickup(client, app)
    p.verdict("human")
    assert "Nvidia" in p.reply()
    return p


def test_the_owner_gets_one_more_call_with_todays_numbers(client, app, owner_alert):
    p = answered(client, app)
    p.send(type="prompt", voicePrompt="I'm busy, call me back in 10 minutes", last=True)
    a = p.reply()
    assert "10 minutes" in a and "Goodbye" in a and p.reply().endswith("<end>")
    p.over()
    assert status_of(owner_alert)["last_result"] == "answered"               # they did hear why we called
    dialed = app.state.twilio.calls.created
    n = len(dialed)
    asyncio.run(check_once(app.state.twilio, force=True))
    assert len(dialed) == n                                                   # not before it is due
    client.post("/admin/market", json={"symbol": "NVDA", "change_pct": -9, "minutes": 60}, headers=ADMIN)
    later = time.time() + 601
    asyncio.run(check_once(app.state.twilio, force=True, now=later))
    assert len(dialed) == n + 1 and dialed[-1]["to"] == get_settings().owner_phone
    asyncio.run(check_once(app.state.twilio, force=True, now=later + 60))
    assert len(dialed) == n + 1 and due() == []                               # once
    job, sid = dialed[-1]["url"].split("job=")[1], "CA" + uuid.uuid4().hex
    t = post_signed(client, "/voice/outbound-answer", {"CallSid": sid, "AccountSid": ACCOUNT, "AnsweredBy": "human"},
                    f"job={job}").text
    assert "calling back" in t and "down 9 percent" in t and "simulated" in t
    post_signed(client, "/voice/status", {"CallSid": sid, "CallStatus": "completed"}, f"job={job}")
    assert status_of(owner_alert)["status"] == "triggered"                    # the alert itself is untouched


def test_an_unanswered_call_back_is_not_repeated(client, app, owner_alert):
    p = answered(client, app)
    p.send(type="prompt", voicePrompt="Call me later", last=True)
    p.reply()
    p.over()
    owner = asyncio.run(db.owner_user(get_settings().owner_phone))
    missed = len(asyncio.run(db.unheard_missed(owner, 0)))
    asyncio.run(check_once(app.state.twilio, force=True, now=time.time() + 601))
    dialed = app.state.twilio.calls.created
    n, job = len(dialed), dialed[-1]["url"].split("job=")[1]
    post_signed(client, "/voice/status", {"CallSid": "CAx", "CallStatus": "no-answer"}, f"job={job}")
    st = status_of(owner_alert)
    assert st["status"] == "triggered" and st["last_result"] == "answered"
    assert len(asyncio.run(db.unheard_missed(owner, 0))) == missed            # they heard this alert already
    asyncio.run(check_once(app.state.twilio, force=True, now=time.time() + 1500))
    assert len(dialed) == n


def test_too_far_away_is_refused_and_the_call_goes_on(client, app, owner_alert):
    p = answered(client, app)
    p.send(type="prompt", voicePrompt="Call me back in five hours", last=True)
    assert "3 hours" in p.reply() and due() == []
    p.send(type="prompt", voicePrompt="Tell me more", last=True)
    assert p.reply()
    p.over()


def test_it_waits_while_the_owner_is_on_the_phone_and_respects_a_pause(client, app, owner_alert):
    p = answered(client, app)
    p.send(type="prompt", voicePrompt="Call me later", last=True)
    p.reply()
    p.over()
    n = len(app.state.twilio.calls.created)
    OWNER_ON_LINE.add("CAother")
    asyncio.run(check_once(app.state.twilio, force=True, now=time.time() + 601))
    assert len(app.state.twilio.calls.created) == n and len(due()) == 1
    OWNER_ON_LINE.discard("CAother")
    asyncio.run(db.run(lambda c: c.execute("UPDATE users SET calls_paused_until=? WHERE kind='owner'", (time.time() + 9999,))))
    asyncio.run(check_once(app.state.twilio, force=True, now=time.time() + 601))
    asyncio.run(db.run(lambda c: c.execute("UPDATE users SET calls_paused_until=NULL")))
    assert len(app.state.twilio.calls.created) == n


def test_a_server_that_was_down_does_not_ring_hours_late(client, app, owner_alert):
    p = answered(client, app)
    p.send(type="prompt", voicePrompt="Call me later", last=True)
    p.reply()
    p.over()
    n = len(app.state.twilio.calls.created)
    asyncio.run(check_once(app.state.twilio, force=True, now=time.time() + 3 * 3600))
    assert len(app.state.twilio.calls.created) == n and due() == []


# ---- guests and judges ----

def guest_on_alert_call(on, app):  # noqa: F811
    c, _ = tour(on)
    c.end()
    (dialed,) = watch(app)
    job, sid = dialed["url"].split("job=")[1], "CA" + uuid.uuid4().hex
    post_signed(on, "/voice/outbound-answer", {"CallSid": sid, "AccountSid": ACCOUNT, "AnsweredBy": "human"}, f"job={job}")
    return Call(on, sid=sid, dial=False)


def test_a_judge_can_ask_too_even_at_night(on, app):  # noqa: F811
    c = guest_on_alert_call(on, app)
    assert "10 minutes" in c.say("Call me back later")
    c.end()
    from tests.test_judge_mode import NIGHT
    asyncio.run(db.run(lambda x: x.execute("UPDATE callbacks SET due_at=?", (NIGHT,))))
    calls = watch(app, NIGHT + 1)
    assert len(calls) == 2 and calls[-1]["to"] == ME


def test_a_guest_is_not_promised_a_call_that_the_limits_or_the_night_forbid(on, app, monkeypatch):  # noqa: F811
    c = guest_on_alert_call(on, app)
    asyncio.run(db.run(lambda x: x.execute("DELETE FROM user_events")))        # an ordinary guest, not a judge
    monkeypatch.setattr("app.voice.session.quiet_for_phone", lambda phone, now: True)
    assert "night" in c.say("Call me back later") and due() == []
    monkeypatch.setattr("app.voice.session.quiet_for_phone", lambda phone, now: False)
    monkeypatch.setattr(get_settings(), "guest_calls_per_day", 0)
    assert "today" in c.say("Call me back later") and due() == []
    c.end()


def test_stopping_the_calls_stops_the_call_back(on, app):  # noqa: F811
    c = guest_on_alert_call(on, app)
    c.say("Call me back later")
    c.end()
    assert len(due()) == 1
    c = Call(on)
    c.say("Stop calling me")
    c.end()
    assert due() == []


def test_only_on_a_call_we_placed(on, app):  # noqa: F811
    c = Call(on)
    a = c.say("Call me back in 10 minutes")
    assert "I'll call you back" not in a and due() == []
    c.end()


def test_a_voicemail_greeting_cannot_ask_for_it(client, app, owner_alert):
    p = Pickup(client, app)
    p.send(type="prompt", voicePrompt="Call me back later", last=True)          # nobody has been recognized yet
    p.verdict("machine_start")
    assert "10 minutes" not in p.reply() and due() == []
    p.over()


def test_nothing_that_was_said_is_stored(client, app, owner_alert):
    p = answered(client, app)
    p.send(type="prompt", voicePrompt="I'm driving, call me back in 7 minutes", last=True)
    p.reply()
    p.over()
    (row,) = due()
    assert "driving" not in json.dumps(row) and get_settings().owner_phone not in json.dumps(row)
