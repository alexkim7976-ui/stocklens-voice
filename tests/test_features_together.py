"""Each feature works alone. These are the places where two of them meet: a feature asked for while a change waits for a yes, while a code
is being typed, while the caller is on hold, or in the middle of the practice. Found by trying 24 things to say in 9 states."""
import asyncio
import json

import pytest

from app import db
from app.agent import confirm
from app.agent.i18n import line
from app.voice import practice
from app.voice.session import SESSIONS
from tests.conftest import FakeLLM
from tests.test_did_you_call_me import tidy  # noqa: F401
from tests.test_judge_mode import on  # noqa: F401
from tests.test_slower import read
from tests.test_verified_guests import CODE, Call, Model


class Proposes:
    """Proposes one alert when asked for one, and otherwise ends with some other question."""

    async def stream(self, system, history, run_tool=None):
        if "Alert me" in history[-1].text:
            await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
            yield "I'll alert you when Nvidia falls 5 percent. Should I save that?"
        else:
            yield "Okay."


def key(c, k):
    c.ws.send_text(json.dumps({"type": "dtmf", "digit": k}))
    return read(c.ws)[0]


def saved(c):
    return len(asyncio.run(db.list_alerts(SESSIONS[c.sid].user_id)))


@pytest.fixture
def waiting(on, app):  # noqa: F811
    app.state.llm = Proposes()
    c = Call(on)
    assert "Should I save that?" in c.say("Alert me if Nvidia drops 5 percent")
    yield c
    c.end()


@pytest.mark.parametrize("yes", ["Yes", "1"])
@pytest.mark.parametrize("meanwhile", ["Give me my receipt", "Do you record this call?", "How do I know it's really you?", "Make a mistake", "Did you just call me?",
                                       "What can you do?", "What did I miss?"])
def test_a_yes_after_something_else_saves_nothing(waiting, meanwhile, yes):
    """"Give me my receipt" said "nothing was saved", and the yes after it saved the alert."""
    assert "othing was saved" in waiting.say(meanwhile) or meanwhile == "What did I miss?"
    key(waiting, yes) if len(yes) == 1 else waiting.say(yes)
    assert saved(waiting) == 0


def test_a_yes_after_the_judge_question_saves_nothing(waiting):
    assert waiting.say("Judge demo") == line("keys_unsaved") + line("judge_ask")
    waiting.say("Yes")
    assert saved(waiting) == 0


@pytest.mark.parametrize("again", ["Say that again", "Speak slower"])
def test_a_yes_after_hearing_it_again_does(waiting, again):
    assert "Nvidia falls 5 percent" in waiting.say(again)
    waiting.say("Yes")
    assert saved(waiting) == 1


def test_a_yes_to_the_code_is_not_a_saved_change(on, app):  # noqa: F811
    app.state.llm = Model()
    c = Call(on)
    c.say("Call my phone")
    c.say("Yes")
    assert "Nothing was saved" in c.say("Give me my receipt") and "saved" not in SESSIONS[c.sid].receipt.counts()
    assert c.keys(CODE).startswith("Your phone is verified")
    c.end()


def test_1_answers_a_question_while_the_judge_code_is_open(on, app):  # noqa: F811
    app.state.llm = Proposes()
    c = Call(on)
    c.say("Judge demo")
    c.say("Alert me if Nvidia drops 5 percent")
    assert key(c, "1").startswith("Done, saved") and SESSIONS[c.sid].judge_entry
    c.end()


def test_judge_demo_twice_asks_for_the_code_again(on, app):  # noqa: F811
    c = Call(on)
    assert c.say("Judge demo") == c.say("Judge demo") == line("judge_ask")
    c.say("Stop calling me")
    assert not SESSIONS[c.sid].judge_entry
    c.end()


@pytest.mark.parametrize("said", ["Show me", "What can you do?", "Practice a scam call", "Make a mistake", "Give me my receipt", "What are my safe words?", "Judge demo", "What did I miss?",
                                  "Main menu", "Hang up"])
def test_clear_requests_are_heard_on_hold(on, app, said):  # noqa: F811
    app.state.llm = FakeLLM(["Okay."])
    c = Call(on)
    c.say("How is Nvidia?")
    c.say("Hold on")
    assert c.say(said) and not SESSIONS[c.sid].on_hold
    c.end()


@pytest.mark.parametrize("said", ["What?", "Bye", "Thanks, bye", "Slow down", "Say that again", "I don't understand", "See you later", "Who is this?", "Help", "Wrong number", "Is this real?",
                                  "I didn't get a text", "No, the blue one", "Can you do that later?"])
def test_talk_in_the_room_is_not(said):
    assert not confirm.meant_for_us(said)


def begin(c):
    c.say("Practice a scam call")
    read(c.ws)


@pytest.mark.parametrize("said", ["What?", "Say that again", "Sorry, I didn't catch that"])
def test_what_is_no_answer_to_the_scammer(on, app, said):  # noqa: F811
    c = Call(on)
    begin(c)
    assert c.say(said) == practice.SCRIPTS[0].opening
    assert c.say("Hmm") == practice.SCRIPTS[0].push                             # the first real answer, so now it pushes
    assert c.say(said) == practice.SCRIPTS[0].push                              # and that is said again too
    assert c.say(said).startswith(line("practice_unclear"))                     # but not for ever
    c.end()


def test_the_words_at_the_end_have_one_meaning(on, app):  # noqa: F811
    """"You gave nothing away. Three signs gave it away." """
    c = Call(on)
    begin(c)
    a = c.say("No")
    assert "told the caller nothing" in a and "Three signs showed that it was a scam" in a and "away" not in a
    c.end()
