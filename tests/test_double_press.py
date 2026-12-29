"""Found by attacking it on December 29: 1 pressed twice in a hurry. Pressed at the same moment, nothing was saved. A little
apart, it was saved, but the second press cut "Done, saved" off and got an answer about something else. Written before the fix."""
import asyncio
import json

import pytest

from app import db
from app.voice.session import SESSIONS
from tests.test_cut_off_read_back import Proposer
from tests.test_hold_on import tidy  # noqa: F401
from tests.test_judge_mode import on  # noqa: F401
from tests.test_slower import ask, read
from tests.test_verified_guests import Call


@pytest.fixture
def c(on, app):  # noqa: F811
    app.state.llm = Proposer()
    call = Call(on)
    ask(call, "Alert me if Tesla drops 5 percent")
    call.llm = app.state.llm
    return call


def saved(c):
    return len(c.ws.portal.call(db.list_alerts, SESSIONS[c.sid].user_id))


def press(c, keys, gap=0.0):
    async def go():
        for i, k in enumerate(keys):
            if i:
                await asyncio.sleep(gap)
            await SESSIONS[c.sid].on_dtmf(k)
    c.ws.portal.call(go)


@pytest.mark.parametrize("n", [2, 3, 12])
@pytest.mark.parametrize("gap", [0.0, 0.02, 0.1])
def test_one_twice_is_one_yes(c, n, gap):
    before = c.llm.calls
    press(c, "1" * n, gap)
    assert read(c.ws)[0].startswith("Done, saved for when Tesla falls 5 percent")
    assert saved(c) == 1 and c.llm.calls == before
    assert SESSIONS[c.sid].turns == 2


def test_the_second_press_cut_the_answer_off_so_it_is_said_again(c):
    press(c, "1")
    first = read(c.ws)[0]
    c.ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "Done,", "durationUntilInterruptMs": 100}))
    press(c, "1")
    assert read(c.ws)[0] == first and saved(c) == 1


def test_two_twice_is_one_no(c):
    press(c, "22", 0.02)
    assert "won't make that change" in read(c.ws)[0] and saved(c) == 0


def test_a_correction_still_counts_as_one(c):
    press(c, "2")
    read(c.ws)
    press(c, "1", 0.02)
    read(c.ws)
    assert saved(c) == 0                                                     # it was cancelled: 1 can't bring it back


def test_yes_yes_spoken(c):
    async def go():
        await SESSIONS[c.sid].on_prompt("Yes")
        await SESSIONS[c.sid].on_prompt("Yes.")
    c.ws.portal.call(go)
    assert read(c.ws)[0].startswith("Done, saved") and saved(c) == 1


def test_a_yes_to_the_next_question_counts(c):
    press(c, "1")
    read(c.ws)
    ask(c, "Alert me if Tesla drops 5 percent")
    press(c, "1")                                                            # at once, but a new question lies between
    read(c.ws)
    assert SESSIONS[c.sid].turns == 4


def test_the_same_key_in_the_menu_counts_twice(c):
    for k in "0332":
        press(c, k)
        said = read(c.ws)[0]
    assert "Tesla falls 5 percent" in said


def test_later_it_is_a_new_answer(c, monkeypatch):
    from app.voice import session
    press(c, "1")
    read(c.ws)
    monkeypatch.setattr(session, "DOUBLE_ANSWER_S", 0.0)
    press(c, "1")
    assert read(c.ws)[0] == "About something else."
