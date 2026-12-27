"""P8: a bad line, an accent, a noisy room. One "Sorry, I didn't catch that" is fine. After the second in a
row the app changes the way instead of asking again: three things to press, and an example to say. The same for
the other direction: someone who asks twice to hear it again is told they can slow it down. Written first."""
import asyncio
import json

import pytest

from app import db
from app.config import get_settings
from app.voice.session import SESSIONS, not_understood
from tests.test_judge_mode import on  # noqa: F401
from tests.test_verified_guests import OPEN, Call

LOST = "Sorry, I didn't catch that. Could you say it again?"


@pytest.fixture(autouse=True)
def tidy(client):
    yield
    for c in list(OPEN):
        c.end()


class Model:
    """Understands anything about a stock, and nothing else."""

    def __init__(self):
        self.asked = []

    async def stream(self, system, history, run_tool=None):
        q = history[-1].text
        self.asked.append(q)
        if "mumble" in q:
            yield LOST
        elif "tool" in q:
            await run_tool("get_quote", {"symbol": "NVDA"})
            yield "I didn't get any news on that, but Nvidia is up."
        else:
            yield "Sure: " + q


@pytest.fixture
def model(app):
    app.state.llm = Model()
    return app.state.llm


@pytest.mark.parametrize("said,want", [
    (LOST, True), ("I'm sorry, I didn't quite understand that.", True), ("Sorry, could you repeat that?", True),
    ("I'm not sure what you mean. Which stock?", True), ("Sorry, I couldn't hear you.", True), ("Could you rephrase that?", True),
    ("Nvidia is down 2 percent.", False), ("I can't give investment advice.", False), ("Sorry, I'm having trouble right now. Could you say that again?", False),
    ("The demo data has no news explaining it.", False), ("Sorry, I couldn't get the price.", False), ("", False),
    ("Nvidia is up. If you didn't catch that, ask again.", False),
])
def test_what_counts_as_not_understood(said, want):
    assert not_understood(said) is want


def test_the_second_time_it_offers_the_keypad(on, model):  # noqa: F811
    c = Call(on)
    assert c.say("mumble") == LOST
    a = c.say("mumble mumble")
    assert a.startswith(LOST.split(".")[0]) and "Press 1 for the market today, 2 for Nvidia, or 3" in a and "how is Apple doing" in a
    assert c.keys("1") == "Sure: How is the market today?"
    c.end()


@pytest.mark.parametrize("key,question", [("2", "How is Tesla doing?"), ("3", "Alert me if Tesla drops 5 percent.")])
def test_it_offers_the_stock_we_talked_about(on, model, key, question):  # noqa: F811
    c = Call(on)
    c.say("How is Tesla?")
    c.say("mumble")
    assert "2 for Tesla" in c.say("mumble")
    assert c.keys(key) == "Sure: " + question
    c.end()


def test_one_understood_answer_starts_the_count_again(on, model):  # noqa: F811
    c = Call(on)
    for said in ("mumble", "How is Apple?", "mumble", "tool please", "mumble"):
        assert "Press 1" not in c.say(said)
    assert "Press 1" in c.say("mumble")
    assert "Press 1" not in c.say("mumble")                                 # and it doesn't nag every time
    assert "Press 1" in c.say("mumble")
    c.end()


def test_the_menu_is_for_the_very_next_answer(on, model):  # noqa: F811
    c = Call(on)
    c.say("mumble")
    c.say("mumble")
    c.say("How is Apple?")
    n = len(model.asked)
    c.keys("2")                                                               # now 2 means "no" again
    assert model.asked[n:] == ["No"]
    c.end()


def test_the_keys_still_mean_yes_and_no_while_something_waits(on, app):  # noqa: F811

    class Unsure(Model):
        async def stream(self, system, history, run_tool=None):
            if "alert" in history[-1].text:
                await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
            yield LOST
    app.state.llm = Unsure()
    c = Call(on)
    c.say("mumble")
    a = c.say("alert mumble")
    assert "Press 1 for the market" not in a
    c.end()


def test_never_while_a_code_is_being_typed(on, model, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "judge_code", "730146")
    c = Call(on)
    c.say("Judge demo")
    c.say("mumble")
    assert "Press 1" not in c.say("mumble")
    c.end()


def test_a_broken_model_is_not_the_callers_fault(on, app):  # noqa: F811
    class Down:
        async def stream(self, system, history, run_tool=None):
            raise RuntimeError("down")
            yield
    app.state.llm = Down()
    c = Call(on)
    for _ in range(3):
        assert "Press 1" not in c.say("How is Apple?")
    c.end()


def test_asking_twice_to_hear_it_again_mentions_the_slower_voice(on, model):  # noqa: F811
    c = Call(on)
    a = c.say("How is Apple?")
    assert c.say("Say that again") == a
    assert c.say("Sorry, what was that?") == "If I'm too fast, say: slow down. Here it is again. " + a
    assert c.say("Say that again") == a                                      # said once, not every time
    c.end()


def test_it_is_on_the_timeline_without_words(on, model):  # noqa: F811
    c = Call(on)
    c.say("mumble")
    c.say("mumble")
    kinds = [e["kind"] for e in SESSIONS[c.sid].events]
    assert kinds.count("not_understood") == 2 and "menu" in kinds
    assert "mumble" not in json.dumps(SESSIONS[c.sid].events)
    c.end()


def test_the_model_is_told_how_to_say_it():
    from app.agent.prompt import build_system_prompt
    assert "Sorry, I didn't catch that. Could you say it again?" in build_system_prompt("Hi")


def test_made_up_names_in_the_menu(on, model, monkeypatch):  # noqa: F811
    from app import fiction
    monkeypatch.setattr(get_settings(), "fictional_companies", True)
    c = Call(on)
    c.say("mumble")
    a = c.say("mumble")
    assert "Nvidia" not in a and "Apple" not in a and fiction.NAMES["NVDA"] in a
    c.end()


def test_nothing_new_in_the_database(on, model):  # noqa: F811
    c = Call(on)
    c.say("mumble")
    c.say("mumble")
    ops = asyncio.run(db.run(lambda x: x.execute("SELECT COUNT(*) FROM operations WHERE call_sid=?", (c.sid,)).fetchone()[0]))
    assert ops == 0
    c.end()
