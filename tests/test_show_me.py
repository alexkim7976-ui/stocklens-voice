"""Q1: anyone who calls can hear what an alert call is like, with two words and no code: "Show me". It happens
on the call they are on, so nobody's phone rings, nothing is saved, and nothing is agreed to by accident.
Written before the code."""
import asyncio
import io
import json
import wave

import pytest

from app import db
from app.agent.confirm import classify_show_me
from app.config import get_settings
from app.voice.session import GREETINGS, SESSIONS
from tests.conftest import FakeLLM
from tests.test_judge_mode import on  # noqa: F401
from tests.test_no_dead_air import OPEN, Pickup
from tests.test_owner_pin import OWNER, PIN, Proposer, connect, incoming, keys, pin_on, reply, say  # noqa: F401
from tests.test_slower import ask
from tests.test_verified_guests import OPEN as CALLS
from tests.test_verified_guests import CODE, Call, verify

RING = {"type": "play", "source": "https://example.test/sounds/ring.wav", "interruptible": True}


@pytest.fixture(autouse=True)
def tidy(client):
    yield
    while OPEN:
        OPEN[-1].close()
    for c in list(CALLS):
        c.end()
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM user_events")))


@pytest.mark.parametrize("said", ["Show me", "show me.", "Okay, show me please", "Show me how it works", "Show me an alert", "Show me an alert call",
                                  "Show me a demo", "Play me an example", "Let me hear an alert", "Can you show me a demo alert?", "Demo please",
                                  "What does an alert call sound like?", "Let me hear it", "Show me the demo"])
def test_what_counts(said):
    assert classify_show_me(said)


@pytest.mark.parametrize("said", ["Show me Nvidia", "Show me my alerts", "Show me the market", "Judge demo", "Run the Nvidia demo", "Don't show me",
                                  "Show me the news", "", "Can you show me how Tesla did?", "Is this a demo?", "show me the money"])
def test_what_does_not(said):
    assert not classify_show_me(said)


def show(c, said="Show me"):
    """The first sentence, what is played, and the alert itself."""
    first, a = ask(c, said)
    from tests.test_slower import read
    second, b = read(c.ws)
    return first, second, a + b


def events():
    return asyncio.run(db.run(lambda c: [dict(r) for r in c.execute("SELECT * FROM user_events")]))


def test_the_whole_thing_in_two_words(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["Fine."])
    c = Call(on)
    first, alert, played = show(c)
    assert first == "This is what an alert call is like."
    assert played == [(0, RING)]
    assert alert.startswith("Hi, this is StockLens Voice, an AI assistant, with the stock alert you asked for.")
    assert "two safe words that only you know" in alert
    assert "In simulated data, Nvidia is down 6.2 percent today, past your 5 percent alert." in alert and "S and P 500" in alert
    assert alert.endswith("Want the details?")
    assert app.state.llm.calls == [] and app.state.twilio.calls.created == []           # no model, no phone rings
    assert "show_me" in [e["kind"] for e in SESSIONS[c.sid].events]
    c.end()


def test_yes_goes_on_like_a_real_alert_with_the_same_numbers(on, app):  # noqa: F811
    systems = []

    class Model:
        async def stream(self, system, history, run_tool=None):
            systems.append(system)
            q = await run_tool("get_quote", {"symbol": "NVDA"})
            yield f"It is {json.dumps(q)}."
    app.state.llm = Model()
    c = Call(on)
    show(c)
    a = c.say("Yes")
    assert "get_market_context" in systems[-1] and "get_news" in systems[-1] and "6.2" in a
    assert "call my phone" in systems[-1]                                    # it can tell them how to get the real thing
    c.end()


def test_only_this_caller_sees_the_drop(on, app):  # noqa: F811
    c = Call(on)
    show(c)
    ((uid, sym, ring),) = [(e["user_id"], e["symbol"], e["ring_once"]) for e in events()]
    assert sym == "NVDA" and ring == 0
    assert "NVDA" not in asyncio.run(db.active_overrides()) and "NVDA" in asyncio.run(db.active_overrides(uid))
    c.end()


def test_yes_to_the_details_never_saves_an_older_question(on, app):  # noqa: F811
    """An open "Should I save that?" and then "Show me": the next yes is about the details."""
    c = Call(on)
    c.say("How is Tesla?")
    assert "Should I save that?" in c.say("Alert me if it drops another 2 percent")
    show(c)
    c.say("Yes")
    n = asyncio.run(db.run(lambda x: x.execute("SELECT COUNT(*) FROM operations WHERE call_sid=? AND state='committed'", (c.sid,)).fetchone()[0]))
    assert n == 0
    c.end()


def test_again_and_after_other_questions(on, app):  # noqa: F811
    c = Call(on)
    show(c)
    c.say("How is Apple?")
    _, alert, _ = show(c, "Show me again")
    assert alert.endswith("Want the details?")
    c.end()


def test_a_verified_phone_is_told_how_to_get_the_real_thing(on, app):  # noqa: F811
    """Its alerts really ring, so a made-up drop must not set one off."""
    c, _ = verify(on)
    before = events()
    a = c.say("Show me")
    assert "real call" in a and events() == before
    c.end()


def test_a_judge_whose_call_is_ready_doesnt_lose_it(on, app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "judge_code", "730146")
    c = Call(on)
    c.say("Judge demo")
    c.keys("730146")
    c.keys("1")
    c.keys(CODE)
    armed = [e for e in events() if e["ring_once"]]
    assert armed
    a = c.say("Show me")
    assert "Hang up now" in a and [e for e in events() if e["ring_once"]] == armed
    c.end()


def test_not_on_a_call_that_is_an_alert_or_the_owners(client, app, owner_alert):
    p = Pickup(client, app)
    p.verdict("human")
    p.reply()
    p.send(type="prompt", voicePrompt="Show me", last=True)
    p.reply()
    assert len(app.state.llm.calls) == 1 and events() == []                   # an ordinary question, for the model
    p.over()


def test_the_ring_is_our_own_sound(client):
    r = client.get("/sounds/ring.wav")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    with wave.open(io.BytesIO(r.content)) as w:
        assert w.getframerate() == 8000 and 0.8 <= w.getnframes() / 8000 <= 2.0


def test_without_sounds_it_still_works(on, app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "sounds", False)
    c = Call(on)
    first, alert, played = show(c)
    assert played == [] and alert.endswith("Want the details?")
    c.end()


def test_the_greeting_says_it():
    for mode in ("inbound",):
        g = GREETINGS[mode]
        assert "show me" in g.lower() and "simulated" in g and "not investment advice" in g and len(g.split()) <= 45


def test_talking_over_the_ring_stops_it(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["Fine."])
    c = Call(on)
    c.ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "Show me", "last": True}))
    c.ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "This is what"}))
    out = []
    c.ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "How is Apple?", "last": True}))
    while not (out and out[-1].get("last") and len(app.state.llm.calls) == 1):
        out.append(c.ws.receive_json())
    assert app.state.llm.calls[0][-1][1] == "How is Apple?"
    c.end()


def test_after_the_pin_the_owner_keeps_the_real_market(pin_on, app):  # noqa: F811
    """The owner's alerts really ring, so a made-up drop must never land in that market."""
    app.state.llm = Proposer()
    incoming(pin_on, "CAshowowner", OWNER)
    ctx, ws = connect(pin_on, "CAshowowner")
    try:
        keys(ws, PIN)
        assert reply(ws).startswith("PIN accepted")
        assert say(ws, "Show me") == "Okay." and events() == []               # an ordinary question, for the model
    finally:
        ctx.__exit__(None, None, None)
