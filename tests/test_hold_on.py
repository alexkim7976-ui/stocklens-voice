"""Q3: "Hold on." Someone is at the door. The app waits quietly, ignores what is said to other people in the
room, and goes on where it was after "I'm back". A yes shouted across the room must never save anything.
Written before the code."""
import asyncio
import json
import time

import pytest

from app import db
from app.agent.confirm import classify_back, classify_hold
from app.config import get_settings
from app.voice import session as mod
from app.voice.session import SESSIONS
from tests.conftest import FakeLLM
from tests.test_judge_mode import on  # noqa: F401
from tests.test_no_dead_air import OPEN, Pickup, wait_for
from tests.test_verified_guests import OPEN as CALLS
from tests.test_verified_guests import Call


@pytest.fixture(autouse=True)
def tidy(client):
    yield
    while OPEN:
        OPEN[-1].close()
    for c in list(CALLS):
        c.end()


@pytest.fixture
def c(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["Fine."])
    return Call(on)


@pytest.mark.parametrize("said", ["Hold on", "Hold on a second", "Okay hold on please", "Hang on", "One moment please", "Just a minute", "Wait a second",
                                  "Give me a minute", "Can you hold?", "Sorry, one sec", "I'll be right back", "Hold on one moment", "Please wait"])
def test_what_counts(said):
    assert classify_hold(said)


@pytest.mark.parametrize("said", ["Wait, is the market down?", "Hold on, how is Tesla?", "What does hold mean?", "Should I hold Nvidia?", "", "Don't wait",
                                  "Wait", "In a minute", "Call me back in a minute", "Do people hold on to Apple?"])
def test_what_does_not(said):
    assert not classify_hold(said)


@pytest.mark.parametrize("said,want", [("I'm back", True), ("Okay, I'm back", True), ("Hello?", True), ("Are you still there?", True), ("Go ahead", True),
                                       ("Thanks for waiting", True), ("I'm ready", True), ("Get the back door", False), ("He's not back yet", False),
                                       ("", False), ("I'll be right back", False)])
def test_what_means_back(said, want):
    assert classify_back(said) is want


def silent(c, *said):
    """Said in the room: no answer comes. (The next real answer is the proof, so nothing is read here.)"""
    for t in said:
        c.ws.send_text(json.dumps({"type": "prompt", "voicePrompt": t, "last": True}))


def test_it_waits_ignores_the_room_and_goes_on(c, app):
    first = c.say("How is Nvidia?")
    assert c.say("Hold on a second") == "Okay, take your time. Say: I'm back, when you're ready."
    n = len(app.state.llm.calls)
    silent(c, "Just put it on the table", "No, the other one", "Thank you so much, bye bye")
    assert c.say("I'm back") == "Welcome back. " + first
    assert len(app.state.llm.calls) == n and SESSIONS[c.sid].turns == 1
    c.end()


def test_the_room_is_not_kept_anywhere(c, app):
    c.say("How is Nvidia?")
    c.say("Hold on")
    silent(c, "My secret is under the mat")
    c.say("I'm back")
    c.say("How is Apple?")
    assert "secret" not in json.dumps(app.state.llm.calls) and "secret" not in json.dumps([t.text for t in SESSIONS[c.sid].history])
    c.end()


def test_a_yes_in_the_room_saves_nothing_and_the_question_is_asked_again(c, app):
    c.say("How is Tesla?")
    q = c.say("Alert me if it drops another 2 percent")
    c.say("Hold on")
    assert c.say("Yes") == "Welcome back. " + q                               # not taken as the answer
    ops = lambda: asyncio.run(db.run(lambda x: [r["state"] for r in x.execute(  # noqa: E731
        "SELECT state FROM operations WHERE call_sid=?", (c.sid,))]))
    assert ops() == ["proposed"]
    assert c.say("Yes").startswith("Done, saved") and ops() == ["committed"]
    c.end()


def test_a_real_question_needs_no_im_back(c, app):
    c.say("Hold on")
    assert c.say("How is Apple doing?") == "Fine."
    assert not SESSIONS[c.sid].on_hold
    c.end()


def test_a_key_ends_it_too(c, app):
    c.say("How is Tesla?")
    c.say("Alert me if it drops another 2 percent")
    c.say("Hang on")
    assert c.keys("1").startswith("Done, saved")                              # a finger on 1 is meant
    c.end()


def test_before_the_first_question(c, app):
    c.say("One moment please")
    assert c.say("I'm back") == "Welcome back. What would you like to know?"
    c.end()


def test_said_in_the_middle_of_an_answer(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["Nvidia is ", "down ", "1.2% ", "today."], delay=0.2)
    c = Call(on)
    c.ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "How is Nvidia?", "last": True}))
    c.ws.receive_json()
    c.ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "Nvidia is"}))
    assert c.say("Hold on").endswith("when you're ready.")
    a = c.say("I'm back")
    assert a == "Welcome back. Nvidia is down 1.2 percent today."
    c.end()


def test_the_silence_timer_waits_too(c, app):
    s = SESSIONS[c.sid] if c.sid in SESSIONS else wait_for(lambda: SESSIONS.get(c.sid))
    s.silence_s = 0.5
    c.say("Hold on")
    s.quiet_since = time.monotonic() - 60
    time.sleep(1.3)
    assert not s.silence_asked and not s.ending and s.on_hold
    c.end()


def test_not_forever(c, app, monkeypatch):
    monkeypatch.setattr(mod, "HOLD_MAX_S", 0.3)
    s = wait_for(lambda: SESSIONS.get(c.sid))
    s.silence_s = 1.0
    c.say("How is Tesla?")
    c.say("Alert me if it drops another 2 percent")
    c.say("Hold on")
    from tests.test_slower import read
    a, _ = read(c.ws)
    assert a == "Are you still there? I haven't saved that change." and not s.on_hold
    c.end()


def test_hold_on_again_while_holding(c, app):
    c.say("Hold on")
    s = SESSIONS[c.sid]
    s.hold_until = 0.0
    silent(c, "Hold on, one more second")
    silent(c, "One more second please")
    c.ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "Hang on", "last": True}))
    wait_for(lambda: s.hold_until > time.monotonic() + 60)                   # more time, and nothing said
    assert c.say("I'm back").startswith("Welcome back")
    c.end()


def test_no_lookups_for_words_in_the_room(c, app):
    c.say("Hold on")
    s = SESSIONS[c.sid]
    c.ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "I bought an apple pie", "last": False}))
    c.say("I'm back")
    assert s.early == {}
    c.end()


def test_the_captions_leave_the_room_out(on, app):  # noqa: F811
    from tests.test_web_call import web  # noqa: F401
    from app import live
    c = Call(on)
    live._EXPECTED.clear()
    live.start(c.sid, "inbound", "Hi", "k")
    c.say("Hold on")
    silent(c, "The baby is asleep")
    c.say("I'm back")
    text = json.dumps(live.for_page("k"))
    assert "Hold on" in text and "baby" not in text and "ignored" in text
    c.end()


def test_on_an_alert_call_it_repeats_the_news(client, app, owner_alert):
    p = Pickup(client, app)
    p.verdict("human")
    p.reply()
    p.send(type="prompt", voicePrompt="Hold on", last=True)
    p.reply()
    p.send(type="prompt", voicePrompt="I'm back", last=True)
    a = p.reply()
    assert a.startswith("Welcome back.") and "Nvidia is down 7 percent" in a
    p.over()


def test_goodbye_in_the_room_does_not_hang_up_but_the_time_limit_still_works(c, app):
    c.say("Hold on")
    s = SESSIONS[c.sid]
    silent(c, "Goodbye", "Bye")
    time.sleep(0.2)
    assert not s.ending
    asyncio.run_coroutine_threadsafe(s.end("time_limit"), s.out._loop if getattr(s.out, "_loop", None) else s.jobs[-1].get_loop()).result(3)
    assert s.ending
    c.end()


def test_the_timeline_has_the_length_and_no_words(c, app):
    c.say("Hold on")
    silent(c, "My secret")
    c.say("I'm back")
    ev = [e for e in SESSIONS[c.sid].events if e["kind"] in ("hold", "back")]
    assert [e["kind"] for e in ev] == ["hold", "back"] and "seconds" in ev[1]["detail"] and "secret" not in json.dumps(ev)
    assert get_settings().silence_seconds == 12
    c.end()
