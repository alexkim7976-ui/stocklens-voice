"""R9: speech recognition gets a hint about what may be said next: yes or no after a question, numbers after "how far", the
stock that is being talked about first. Twilio takes a new list during the call. If it refuses one, the call must go on
exactly as before, with the list it started with. Written before the code."""
import re

import pytest

from app import fiction
from app.config import get_settings
from app.market.mock import NAMES, STOCKS
from app.voice import hints
from app.voice.session import SESSIONS
from app.voice.twiml import relay_twiml, stt_hints
from tests.conftest import FakeLLM
from tests.test_hold_on import tidy  # noqa: F401
from tests.test_judge_mode import on  # noqa: F401
from tests.test_slower import ask, read
from tests.test_verified_guests import Call


@pytest.fixture
def h(monkeypatch, on, app):  # noqa: F811
    monkeypatch.setattr(get_settings(), "dynamic_hints", True)
    app.state.llm = FakeLLM(["Tesla is moving up today. Want the headlines?"])
    return Call(on)


def sent(c, text):
    """What was sent with and right after the answer to `text`."""
    said, others = ask(c, text)
    c.ws.send_json({"type": "prompt", "voicePrompt": "say that again", "last": True})       # its answer comes after the hint
    _, after = read(c.ws)
    return said, [m for _, m in others + after if m["type"] == "hints"]


# ---------------- the lists ----------------

MOMENTS = [dict(), dict(yes_no=True), dict(number=True), dict(on_hold=True), dict(recent=["TSLA"]), dict(recent=["AMD", "META"], yes_no=True)]


@pytest.mark.parametrize("m", MOMENTS)
def test_every_list_has_every_company_and_a_sane_size(m):
    words = hints.for_moment(**m).split(", ")
    assert {NAMES[s] for s in STOCKS} <= set(words)                        # people change the subject whenever they like
    assert len(words) == len(set(words)) <= 50 and len(", ".join(words)) < 700
    assert all(re.fullmatch(r"[A-Za-z0-9' ]+", w) for w in words)


def test_what_is_likely_comes_first():
    assert hints.for_moment(yes_no=True).startswith("yes, no, ")
    assert "percent" in hints.for_moment(number=True).split(", ")[:3] and "10 percent" in hints.for_moment(number=True)
    assert hints.for_moment(on_hold=True).startswith("I'm back")
    assert hints.for_moment(recent=["TSLA"]).startswith("Tesla, ") and hints.for_moment(recent=["TSLA"]) != hints.for_moment(recent=["AMD"])
    assert "yes" not in hints.for_moment(recent=["TSLA"]).split(", ")


def test_made_up_names_in_the_video(monkeypatch, app):
    monkeypatch.setattr(get_settings(), "fictional_companies", True)
    text = hints.for_moment(recent=["TSLA"], yes_no=True)
    assert fiction.NAMES["TSLA"] in text and not any(NAMES[s] in text for s in STOCKS)


@pytest.mark.parametrize("last,kind", [
    ("Should I save that?", "yes_no"), ("Tesla is up. Want the headlines?", "yes_no"), ("How far should it move?", "number"),
    ("What level of alert would you like to set?", "number"), ("What percent should it drop?", "number"), ("How many shares do you have?", "number"),
    ("Which stock?", None), ("Tesla is up 2.5 percent.", None), ("", None), ("Should I save that? Say yes, or press 1 to confirm or 2 to cancel.", "yes_no"),
])
def test_which_question_was_asked(last, kind):
    asked = hints.asked(last)
    assert [k for k, v in asked.items() if v] == ([kind] if kind else [])


# ---------------- on the call ----------------

def test_after_a_yes_or_no_question(h):
    _, got = sent(h, "How is Tesla?")
    assert len(got) == 1 and set(got[0]) == {"type", "hints"}
    assert got[0]["hints"].startswith("yes, no, ") and got[0]["hints"].index("Tesla") < got[0]["hints"].index("Apple")


def test_the_same_list_is_not_sent_twice(h):
    sent(h, "How is Tesla?")
    assert sent(h, "How is Tesla?")[1] == []


def test_on_hold_it_listens_for_im_back(h):
    _, got = ask(h, "Hold on")
    c = SESSIONS[h.sid]
    assert c.hints.startswith("I'm back")
    ask(h, "I'm back")
    assert not c.hints.startswith("I'm back")


def test_nothing_the_caller_said_is_in_it(h):
    sent(h, "My name is Zebedee, how is Tesla?")
    assert "Zebedee" not in SESSIONS[h.sid].hints


def test_it_can_be_switched_off(monkeypatch, on, app):  # noqa: F811
    monkeypatch.setattr(get_settings(), "dynamic_hints", False)
    app.state.llm = FakeLLM(["Want the headlines?"])
    assert sent(Call(on), "How is Tesla?")[1] == []


def refuse(c, words):
    c.ws.portal.call(SESSIONS[c.sid].on_error, words)


@pytest.mark.parametrize("words", ["Transcription for 'en-US' is not configured", "Parameter hints is not allowed", "Invalid message"])
def test_a_refusal_ends_the_trying_and_nothing_else(h, words):
    sent(h, "How is Tesla?")
    refuse(h, words)
    said, got = sent(h, "How is Apple?")
    assert got == [] and said.startswith("Tesla is moving up") and not SESSIONS[h.sid].ending


def test_a_refused_list_is_not_taken_for_a_refused_voice(h):
    ask(h, "How is Tesla?")
    ask(h, "Speak slower")
    s = SESSIONS[h.sid]
    refuse(h, "Transcription for 'en-US' is not configured")
    assert s.slow and s.can_slow and not s.can_hint                          # still slow, and nobody was told otherwise


def test_a_refused_voice_is_still_told(h):
    ask(h, "How is Tesla?")
    ask(h, "Speak slower")
    refuse(h, "TTS for 'en-US' is not configured: voice")
    assert not SESSIONS[h.sid].slow and SESSIONS[h.sid].can_hint


def test_an_error_about_something_else_changes_nothing(h):
    ask(h, "How is Tesla?")
    s = SESSIONS[h.sid]
    s.hints_sent -= 60
    refuse(h, "Something went wrong")
    assert s.can_hint


def test_after_a_new_connection_it_is_sent_again(h):
    ask(h, "How is Tesla?")
    s = SESSIONS[h.sid]
    s.new_line()
    assert s.hints == stt_hints()


def test_the_first_list_is_still_in_the_call_setup(app):
    assert 'hints="' in relay_twiml("Hi", {}) and "Nvidia" in stt_hints()


def test_a_reply_that_was_cut_off_does_not_change_it(h):
    s_before = None
    ask(h, "How is Tesla?")
    s = SESSIONS[h.sid]
    s_before = s.hints
    h.ws.send_json({"type": "interrupt", "utteranceUntilInterrupt": "Tesla", "durationUntilInterruptMs": 200})
    ask(h, "Say that again")
    assert s.hints == s_before


def test_it_is_on_unless_switched_off():
    from app.config import Settings
    assert Settings.model_fields["dynamic_hints"].default is True
