"""P7: "Please speak slower", for anyone who finds the voice too fast. The voice itself slows down through
Twilio's config message, and the last answer is said again. It is kept for that person's next alert call.
If Twilio refuses the change, the app says so instead of pretending. Written before the code."""
import asyncio
import json

import pytest

from app import db
from app.agent.confirm import classify_speed
from app.config import Settings, get_settings
from app.voice.twiml import relay_twiml
from tests.conftest import FakeLLM
from tests.test_judge_mode import on  # noqa: F401
from tests.test_no_dead_air import OPEN, Pickup
from tests.test_verified_guests import OPEN as CALLS
from tests.test_verified_guests import Call, verify


@pytest.fixture(autouse=True)
def tidy(client):
    yield
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM person_prefs")))
    while OPEN:
        OPEN[-1].close()
    for c in list(CALLS):
        c.end()


@pytest.mark.parametrize("said,want", [
    ("Speak slower", "slow"), ("Can you speak more slowly please?", "slow"), ("Slow down", "slow"), ("Talk slower please", "slow"),
    ("You're talking too fast", "slow"), ("That's too fast", "slow"), ("too fast", "slow"), ("Say that again slowly", "slow"),
    ("Could you say it again more slowly?", "slow"), ("Sorry, can you slow down a little", "slow"), ("A bit slower please", "slow"),
    ("Speak faster", "normal"), ("Normal speed please", "normal"), ("You can speak normally again", "normal"),
    ("You're too slow", "normal"), ("Speed up please", "normal"), ("Talk at a normal speed", "normal"),
    ("Did the market slow down?", None), ("Is Nvidia growing too fast?", None), ("Why is it falling faster?", None),
    ("Is the economy slowing down?", None), ("How fast did Tesla drop?", None), ("", None), ("Don't slow down", None),
])
def test_what_counts(said, want):
    assert classify_speed(said) == want


def read(ws):
    """Everything up to the end of one reply: the text, and the other messages with their place."""
    out, other = [], []
    while True:
        m = ws.receive_json()
        if m["type"] != "text":
            other.append((len("".join(out)), m))
            continue
        out.append(m["token"])
        if m.get("last"):
            return "".join(out).strip(), other


def ask(c, text):
    c.ws.send_text(json.dumps({"type": "prompt", "voicePrompt": text, "last": True}))
    return read(c.ws)


def test_the_voice_changes_first_and_the_answer_is_said_again(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["Nvidia is down 1.2% today."])
    c = Call(on)
    first, _ = ask(c, "How is Nvidia?")
    text, other = ask(c, "Can you speak slower?")
    assert text == "Okay, slower. " + first
    ((place, m),) = other
    assert place == 0                                             # before the words, so they are slow already
    assert m == {"type": "config", "language": {"ttsProvider": "ElevenLabs", "voice": get_settings().voice_slow}}
    assert len(app.state.llm.calls) == 1                          # the model wasn't needed
    text, other = ask(c, "Normal speed please")
    assert text.startswith("Okay, back to normal speed.") and other[0][1]["language"]["voice"] == get_settings().voice_normal
    c.end()


def test_asked_twice_the_voice_is_not_sent_twice(on, app):  # noqa: F811
    c = Call(on)
    ask(c, "Slow down")
    text, other = ask(c, "Slow down")
    assert other == [] and text.startswith("I'm already speaking as slowly as I can.")
    c.end()


def test_before_any_question(on, app):  # noqa: F811
    c = Call(on)
    text, other = ask(c, "Speak slower")
    assert other and text.startswith("Okay, slower. Hi, this is StockLens Voice")       # the greeting again
    c.end()


def test_an_open_question_stays_open(on, app):  # noqa: F811
    c = Call(on)
    ask(c, "How is Tesla?")
    q, _ = ask(c, "Alert me if it drops another 2 percent")
    text, _ = ask(c, "Slow down please")
    assert text == "Okay, slower. " + q
    assert ask(c, "Yes")[0].startswith("Done, saved")
    c.end()


def test_the_model_is_told_to_keep_it_short(on, app):  # noqa: F811
    seen = []

    class Model:
        async def stream(self, system, history, run_tool=None):
            seen.append(system)
            yield "Okay."
    app.state.llm = Model()
    c = Call(on)
    ask(c, "Hello")
    ask(c, "Slow down")
    ask(c, "How is Nvidia?")
    ask(c, "Normal speed")
    ask(c, "How is Apple?")
    assert ["asked you to speak slowly" in s for s in seen] == [False, True, False]
    c.end()


def test_speak_normally_ends_both_modes(on, app):  # noqa: F811
    from app.voice.session import SESSIONS
    c = Call(on)
    ask(c, "Slow down")
    ask(c, "Use simple words")
    text, other = ask(c, "Speak normally")
    s = SESSIONS[c.sid]
    assert not s.plain and not s.slow and other[0][1]["language"]["voice"] == get_settings().voice_normal
    c.end()


def test_if_twilio_refuses_it_says_so(on, app):  # noqa: F811
    from app.voice.session import SESSIONS
    c = Call(on)
    ask(c, "Slow down")
    c.ws.send_text(json.dumps({"type": "error", "description": "Invalid provider/voice/model combination"}))
    text, _ = read(c.ws)
    assert "can't change my speed on this call" in text
    assert not SESSIONS[c.sid].slow
    text, other = ask(c, "Slow down")                             # no loop: it isn't tried again
    assert other == [] and "can't change my speed" in text
    c.end()


def test_other_errors_are_not_mistaken_for_it(on, app):  # noqa: F811
    from app.voice.session import SESSIONS
    app.state.llm = FakeLLM(["Fine."])
    c = Call(on)
    c.ws.send_text(json.dumps({"type": "error", "description": "Invalid voice"}))       # nothing was asked for
    assert ask(c, "How is Nvidia?")[0] == "Fine."
    ask(c, "Slow down")
    c.ws.send_text(json.dumps({"type": "error", "description": "Text to speech timeout"}))
    ask(c, "How is Apple?")
    assert SESSIONS[c.sid].slow
    c.end()


def test_the_next_alert_call_is_slow_from_its_first_word(client, app, owner_alert):
    p = Pickup(client, app)
    assert get_settings().voice_slow not in p.twiml
    p.verdict("human")
    p.reply()
    p.send(type="prompt", voicePrompt="Speak slower", last=True)
    read(p.ws)
    p.over()
    asyncio.run(db.run(lambda c: c.execute("UPDATE alerts SET status='armed', next_attempt_at=NULL, attempts=0")))
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM rate_events")))
    p = Pickup(client, app)
    assert f'voice="{get_settings().voice_slow}"' in p.twiml and 'ttsProvider="ElevenLabs"' in p.twiml
    p.verdict("human")
    p.reply()
    p.send(type="prompt", voicePrompt="Normal speed", last=True)
    text, other = read(p.ws)
    assert other[0][1]["language"]["voice"] == get_settings().voice_normal
    p.over()
    assert asyncio.run(db.person_prefs(asyncio.run(db.owner_user("+12025550123"))))["slow"] == 0


def test_a_stranger_changes_only_their_own_call(on, app):  # noqa: F811
    c = Call(on, frm="+12025550123")                              # the owner's number, no PIN
    ask(c, "Slow down")
    c.end()
    assert not asyncio.run(db.person_prefs(asyncio.run(db.owner_user("+12025550123"))))["slow"]
    assert asyncio.run(db.run(lambda x: x.execute("SELECT COUNT(*) FROM person_prefs").fetchone()[0])) == 0


def test_a_guest_who_verifies_keeps_it_and_stopping_deletes_it(on, app):  # noqa: F811
    c = Call(on)
    ask(c, "Slow down")
    c.end()
    c, _ = verify(on)
    ask(c, "Slow down")
    uid = asyncio.run(db.guest_user(c.sid))
    assert asyncio.run(db.person_prefs(uid))["slow"] == 1
    ask(c, "Stop calling me")
    assert asyncio.run(db.person_prefs(uid))["slow"] == 0
    c.end()


def test_twiml_and_the_simple_retry():
    x = relay_twiml("Hi", {}, slow=True)
    assert f'voice="{get_settings().voice_slow}"' in x
    assert "voice=" not in relay_twiml("Hi", {}) and "voice=" not in relay_twiml("Hi", {}, slow=True, basic=True)


@pytest.mark.parametrize("bad", ["UgBBYS2sOqTuMpoF3BR0-v4-0.8_0.5_0.5", "short", "UgBBYS2sOqTuMpoF3BR0-flash_v2-0.5_0.5_0.5",
                                 "UgBBYS2sOqTuMpoF3BR0-flash_v2-0.8"])
def test_a_voice_twilio_would_refuse_stops_the_start(bad):
    with pytest.raises(Exception, match="VOICE_SLOW"):
        Settings(voice_slow=bad)


def test_it_can_be_switched_off(on, app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "voice_slow", "")
    c = Call(on)
    text, other = ask(c, "Slow down")
    assert other == [] and "can't change my speed" in text
    c.end()


def test_normal_mode_ends_both_too(on, app):  # noqa: F811
    from app.voice.session import SESSIONS
    c = Call(on)
    ask(c, "Slow down")
    _, other = ask(c, "Normal mode")
    assert other and not SESSIONS[c.sid].slow
    c.end()


def test_said_in_the_middle_of_an_answer_the_question_is_answered_again_slowly(on, app):  # noqa: F811
    """People say it exactly when it is too fast: while the answer is still coming."""
    app.state.llm = FakeLLM(["Nvidia is ", "down ", "1.2% ", "today."], delay=0.2)
    c = Call(on)
    c.ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "How is Nvidia?", "last": True}))
    assert c.ws.receive_json()["token"].startswith("Nvidia")
    c.ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "Nvidia is"}))
    c.ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "You're talking too fast", "last": True}))
    text, other = read(c.ws)
    assert [m["type"] for _, m in other] == ["config"]
    assert text.endswith("Okay, slower. Nvidia is down 1.2 percent today."), text
    c.end()


def test_a_cut_off_yes_is_not_said_again_for_the_caller(on, app):  # noqa: F811
    from app.voice.session import SESSIONS
    c = Call(on)
    ask(c, "Hello")
    s = SESSIONS[c.sid]
    s.last_reply, s.last_user_text = None, type(s.last_user_text)("Yes")
    turns = s.turns
    text, _ = ask(c, "Slower please")
    assert text == "Okay, slower. What would you like to know?" and s.turns == turns
    c.end()
