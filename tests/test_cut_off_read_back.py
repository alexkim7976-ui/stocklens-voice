"""Found by using the app like someone in a hurry: people press 1 as soon as they know what it will do, long before "or 2
to cancel". Everything that changes was heard, so that is a yes. If part of the change was not heard, nothing is saved,
and the whole of it is said once more instead of an answer about something else. Written before the fix."""
import json

import pytest

from app.agent.confirm import classify_hold, classify_show_me, heard_enough
from app.voice.session import SESSIONS
from tests.conftest import FakeLLM
from tests.test_hold_on import tidy  # noqa: F401
from tests.test_judge_mode import on  # noqa: F401
from tests.test_keypad_menu import saved
from tests.test_slower import ask, read
from tests.test_verified_guests import Call

KEYS = "An alert when Tesla falls 5 percent or more in a day. Press 1 to save it, or 2 to cancel."
SAID = "I can save an alert for when Tesla falls 5 percent or more in a day. Should I save that? Say yes, or press 1 to confirm or 2 to cancel."
TEXT = "Text a code to the phone you're calling from. Entering it means you agree to automated alert calls there for 7 days, at most 2 a day. Should I send the code?"


@pytest.mark.parametrize("full,heard", [
    (KEYS, KEYS), (KEYS, "An alert when Tesla falls 5 percent or more in a day. Press 1 to save it"),
    (KEYS, "An alert when Tesla falls 5 percent or more in a day. Press"), (KEYS, "An alert when Tesla falls 5 percent or more in a day."),
    (SAID, "I can save an alert for when Tesla falls 5 percent or more in a day. Should I save"),
    (SAID, "Welcome back. I can save an alert for when Tesla falls 5 percent or more in a day. Should I"),   # words of ours before it
    (KEYS, KEYS + " Press 0 for the menu."), (TEXT, TEXT[:-20]),
])
def test_all_that_changes_was_heard(full, heard):
    assert heard_enough(full, heard)


@pytest.mark.parametrize("full,heard", [
    (KEYS, ""), (KEYS, "An alert when Tesla"), (KEYS, "An alert when Tesla falls 5"), (KEYS, "An alert when Tesla falls 5 percent or more in a"),
    (SAID, "I can save an alert"), (KEYS, "Something else entirely"), ("", "yes"), ("", ""),
    (TEXT, TEXT[:TEXT.index("Entering")]), (TEXT, TEXT[:TEXT.index("at most")]),
    ("Should I save that? It's for Tesla, down 5 percent.", "Should I save that?"),                         # the change comes after the question
    ("Set Tesla to 5 percent. Should I save that? And delete Apple.", "Set Tesla to 5 percent. Should I save that?"),
    (KEYS, "a"), ("Should I save that?", "Should I"),                                                          # never said what
])
def test_part_of_it_was_not(full, heard):
    assert not heard_enough(full, heard)


@pytest.fixture
def c(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["About something else."])
    call = Call(on)
    call.llm = app.state.llm
    return call


def to_the_read_back(c):
    for k in "03":
        c.keys(k)
    c.keys("3")
    return c.keys("2")


def cut(c, heard):
    c.ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": heard, "durationUntilInterruptMs": 900}))


def test_one_pressed_before_or_2_to_cancel_saves(c):
    assert KEYS in to_the_read_back(c)
    cut(c, "An alert when Tesla falls 5 percent or more in a day. Press 1 to save it")
    assert c.keys("1").startswith("Done, saved for when Tesla falls 5 percent")
    assert [(a["symbol"], a["threshold_pct"]) for a in saved(c.sid)] == [("TSLA", 5.0)] and c.llm.calls == []


def test_one_pressed_too_early_saves_nothing_and_says_it_again(c):
    to_the_read_back(c)
    cut(c, "An alert when Tes")
    again = c.keys("1")
    assert saved(c.sid) == [] and c.llm.calls == []
    assert "Tesla falls 5 percent or more in a day" in again and "Should I do that?" in again
    assert c.keys("1").startswith("Done, saved") and len(saved(c.sid)) == 1


def test_too_early_twice_still_saves_nothing(c):
    to_the_read_back(c)
    for _ in range(3):
        cut(c, "Let me")
        assert "Tesla falls 5 percent" in c.keys("1") and saved(c.sid) == []


def test_two_pressed_early_cancels(c):
    to_the_read_back(c)
    cut(c, "An alert when Tes")
    assert "won't make that change" in c.keys("2")
    c.keys("1")
    assert saved(c.sid) == []


class Proposer:
    calls = 0

    async def stream(self, system, history, run_tool=None):
        self.calls += 1
        if "alert me" in history[-1].text.lower():
            await run_tool("propose_alert", {"symbol": "TSLA", "direction": "down", "threshold_pct": 5})
            yield SAID
        else:
            yield "About something else."


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("heard,ok", [("I can save an alert for when Tesla falls 5 percent or more in a day. Should I save", True), ("I can save", False)])
def test_the_same_for_a_spoken_yes(on, app, heard, ok, late):  # noqa: F811
    app.state.llm = m = Proposer()
    c = Call(on)
    ask(c, "Alert me if Tesla drops 5 percent")
    s = SESSIONS[c.sid]
    if late:                                                                # Twilio may send the two in either order
        async def both():
            await s.on_prompt("Yes")
            await s.on_interrupt(heard)
        c.ws.portal.call(both)
        text, _ = read(c.ws)
    else:
        cut(c, heard)
        text, _ = ask(c, "Yes")
    assert m.calls == 1
    if ok:
        assert text.startswith("Done, saved") and len(saved(c.sid)) == 1
    else:
        assert "Tesla falls 5 percent" in text and "Should I do that?" in text and saved(c.sid) == []
        assert ask(c, "Yes")[0].startswith("Done, saved") and len(saved(c.sid)) == 1


def test_other_words_after_a_cut_go_to_the_model_and_the_change_is_gone(on, app):  # noqa: F811
    app.state.llm = Proposer()
    c = Call(on)
    ask(c, "Alert me if Tesla drops 5 percent")
    cut(c, "I can save")
    assert ask(c, "How is Apple?")[0] == "About something else."
    ask(c, "Yes")
    assert saved(c.sid) == []


# ---------------- "Show me", then "hold on"; a stray key while waiting ----------------

def shown(c):
    ask(c, "Show me")
    return read(c.ws)[0]


def test_show_me_as_the_first_thing_is_still_there_after_a_wait(c):
    alert = shown(c)
    ask(c, "Hold on")
    back, _ = ask(c, "I'm back")
    assert back.startswith("Welcome back. In simulated data, Nvidia is down 6.2 percent") and back.endswith("Want the details?")
    assert "Hi, this is StockLens Voice" in alert and "Hi, this is" not in back       # said once is enough


def test_a_key_that_means_nothing_ends_the_wait_out_loud(c):
    ask(c, "Hold on")
    assert c.keys("7").startswith("Welcome back.")
    assert not SESSIONS[c.sid].on_hold


@pytest.mark.parametrize("said", ["Say that again", "Speak slower", "Hold on"])
def test_a_menu_that_is_read_out_again_still_works(c, said):
    c.keys("0")
    c.keys("3")                                                             # an alert for which stock?
    again, _ = ask(c, said)
    if said == "Hold on":
        again, _ = ask(c, "I'm back")
    assert "3 for Tesla" in again
    assert "Tesla drops 3 percent" in c.keys("3")                           # and not a yes, a no or nothing


@pytest.mark.parametrize("said", ["Show me what an alert call is like", "I want to hear an alert", "Play the alert", "Show it to me", "Play a demo",
                                  "Show me what it's like", "I'd like to hear an alert call", "Show me what it sounds like"])
def test_more_ways_to_ask_for_it(said):
    assert classify_show_me(said)


@pytest.mark.parametrize("said", ["Show me Apple", "I want an alert", "I want to hear about Tesla", "Play the news", "Show me my alerts", "Show me what Tesla is like",
                                  "I want to hear my alerts"])
def test_but_not_these(said):
    assert not classify_show_me(said)


@pytest.mark.parametrize("said", ["Hold on, I have another call", "Hold on, let me check", "Let me think", "Can you wait?", "Can you wait a minute?", "Hold on, someone's at the door"])
def test_more_ways_to_ask_for_a_moment(said):
    assert classify_hold(said)


@pytest.mark.parametrize("said", ["Hold on, let me check Apple", "Let me think about Tesla", "Hold on, is the market open?", "Can you wait for Tesla to drop?", "Let me check my alerts"])
def test_and_not_these(said):
    assert not classify_hold(said)
