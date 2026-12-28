"""Q6: the whole app without saying a word: 0 opens a menu, and every step, from a price to a saved alert, is a
key. For someone who can't speak, a noisy street, or a quiet train. Written before the code."""
import asyncio
import json

import pytest

from app import db
from app.config import get_settings
from app.market.mock import MockMarket
from app.voice.session import GREETINGS, SESSIONS
from tests.conftest import FakeLLM
from tests.test_judge_mode import on  # noqa: F401
from tests.test_no_dead_air import OPEN, Pickup
from tests.test_slower import read
from tests.test_verified_guests import OPEN as CALLS
from tests.test_verified_guests import Call

MAIN = ("Keypad menu. Press 1 for the market today, 2 for a stock, 3 to set an alert, 4 for your alerts, 5 to hear what an "
        "alert call is like, or 6 to get real calls on your phone. Press 0 for this menu at any time.")
PICK = "Press 1 for Nvidia, 2 for Apple, 3 for Tesla, 4 for Microsoft, 5 for Amazon, 6 for Meta, 7 for Alphabet, 8 for AMD."


@pytest.fixture(autouse=True)
def tidy(client):
    yield
    while OPEN:
        OPEN[-1].close()
    for c in list(CALLS):
        c.end()
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM user_events")))


class Echo:
    """Answers with the question, so a test sees exactly what a key stood for."""

    def __init__(self):
        self.asked = []

    async def stream(self, system, history, run_tool=None):
        self.asked.append(history[-1].text)
        yield "Sure: " + history[-1].text


@pytest.fixture
def c(on, app):  # noqa: F811
    app.state.llm = Echo()
    call = Call(on)
    call.model = app.state.llm
    return call


def saved(sid):
    return asyncio.run(db.run(lambda c: [dict(r) for r in c.execute(
        "SELECT a.* FROM alerts a JOIN users u ON u.id=a.user_id WHERE u.guest_call=? AND a.status != 'deleted'", (sid,))]))


def test_zero_opens_it(c):
    assert c.keys("0") == MAIN
    assert SESSIONS[c.sid].turns == 0 and c.model.asked == []
    c.end()


def test_the_market(c):
    c.keys("0")
    assert c.keys("1") == "Sure: How is the market today? Press 0 for the menu."
    c.end()


@pytest.mark.parametrize("key,name", [("1", "Nvidia"), ("3", "Tesla"), ("7", "Alphabet"), ("8", "AMD")])
def test_a_stock(c, key, name):
    c.keys("0")
    assert c.keys("2") == "Which stock? " + PICK
    assert c.keys(key) == f"Sure: How is {name} doing? Press 0 for the menu."
    c.end()


def test_an_alert_from_the_first_key_to_the_last(c):
    c.keys("0")
    assert c.keys("3") == "An alert for which stock? " + PICK
    assert c.keys("3") == ("When should it go off? Press 1 if Tesla drops 3 percent, 2 for 5 percent, or 3 for 10 percent. "
                           "Press 4 if it rises 3 percent, 5 for 5 percent, or 6 for 10 percent.")
    a = c.keys("2")
    assert a == "An alert when Tesla falls 5 percent or more in a day. Press 1 to save it, or 2 to cancel." and saved(c.sid) == []
    a = c.keys("1")
    assert a.startswith("Done, saved") and a.endswith("Press 0 for the menu.")
    (got,) = saved(c.sid)
    assert (got["symbol"], got["direction"], got["threshold_pct"]) == ("TSLA", "down", 5.0)
    assert c.model.asked == []                                                # the model had no part in it
    c.end()


def test_rises_too_and_two_cancels(c):
    c.keys("0")
    c.keys("3")
    c.keys("1")
    assert "Nvidia rises 10 percent" in c.keys("6")
    assert c.keys("2").startswith("Okay, I won't make that change.")
    assert saved(c.sid) == []
    c.end()


def test_your_alerts(c):
    c.keys("0")
    assert c.keys("4") == "You have no alerts yet. Press 0 for the menu."
    for k in "031":
        c.keys(k)
    c.keys("2")
    c.keys("1")
    c.keys("0")
    a = c.keys("4")
    assert a == "You have 1 alert. One goes off when Nvidia falls 5 percent or more in a day. Press 0 for the menu."
    c.end()


def test_hearing_a_demo(c):
    c.keys("0")
    assert c.keys("5") == "This is what an alert call is like."
    a, _ = read(c.ws)
    assert "Nvidia is down 6.2 percent" in a and a.endswith("Want the details? Press 1 for yes, or 0 for the menu.")
    a = c.keys("1")
    assert a.startswith("Sure: Yes")
    c.end()


def test_a_key_that_is_not_there_says_the_same_menu_again(c):
    c.keys("0")
    c.keys("2")
    assert c.keys("9") == "That key isn't in this menu. " + PICK
    assert "Nvidia" in c.keys("1")
    c.end()


def test_zero_while_a_change_waits_closes_it_first(c):
    for k in "0322":
        c.keys(k)
    a = c.keys("0")
    assert a == "Okay, nothing was saved. " + MAIN
    c.keys("1")                                                               # the market, not a yes
    assert saved(c.sid) == [] and c.model.asked == ["How is the market today?"]
    c.end()


def test_speaking_works_at_any_point_and_closes_the_menu(c):
    c.keys("0")
    c.say("How is Apple?")
    assert c.keys("1") == "Sure: Yes"                                         # 1 is yes again
    c.end()


def test_said_out_loud(c):
    for said in ("Menu", "Keypad menu please", "Open the menu"):
        assert c.say(said) == MAIN
    c.say("What's on the menu for the market?")
    assert len(c.model.asked) == 1
    c.end()


def test_only_people_who_use_keys_hear_about_the_menu_every_time(c):
    assert c.say("How is Apple?") == "Sure: How is Apple?"
    c.end()


def test_a_typed_code_is_never_a_menu(on, app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "judge_code", "700146")
    c = Call(on)
    c.say("Judge demo")
    a = c.keys("700146")
    assert "Keypad menu" not in a and SESSIONS[c.sid].judge
    c.end()


def test_the_limits_still_hold(c):
    def fill(x):
        uid = x.execute("SELECT id FROM users WHERE guest_call=?", (c.sid,)).fetchone()[0]
        for i in range(5):
            x.execute("INSERT INTO alerts (user_id, symbol, direction, threshold_pct, created_at, updated_at) "
                      "VALUES (?, 'AAPL', 'down', ?, 1, 1)", (uid, 10 + i))
    c.keys("0")
    asyncio.run(db.run(fill))
    for k in "33":
        c.keys(k)
    assert "already have five alerts" in c.keys("2")
    c.end()


def test_the_market_agrees_with_what_is_said(c):
    """"Drops 3 percent" on a day it is down more already: the read-back is the same as for a spoken alert."""
    assert MockMarket().quote("TSLA", {}).price > 0
    for k in "0331":
        a = c.keys(k)
    assert a.startswith("An alert when Tesla falls 3 percent")
    c.end()


def test_on_an_alert_call_the_news_comes_first(client, app, owner_alert):
    p = Pickup(client, app)
    p.send(type="dtmf", digit="0")
    a = p.reply()
    assert "Nvidia is down 7 percent" in a
    p.send(type="dtmf", digit="0")
    assert p.reply().startswith("Keypad menu.")
    p.over()


def test_made_up_names(on, app, monkeypatch):  # noqa: F811
    from app import fiction
    monkeypatch.setattr(get_settings(), "fictional_companies", True)
    c = Call(on)
    c.keys("0")
    a = c.keys("2")
    assert "Nvidia" not in a and "Apple" not in a and fiction.NAMES["NVDA"] in a
    c.end()


def test_silence_mentions_it_and_so_does_the_greeting(c, app):
    from app.agent.i18n import line
    assert "0" in line("still_there_keys") and "press 0" in GREETINGS["inbound"].lower()
    app.state.llm = FakeLLM(["Fine."])
    c.end()


def test_the_timeline_has_no_keys(c):
    for k in "032":
        c.keys(k)
    text = json.dumps(SESSIONS[c.sid].events)
    assert "keypad" in text and "AAPL" not in text and "Apple" not in text
    c.end()


def test_real_calls_on_this_phone_too(c):
    c.keys("0")
    assert c.keys("6").startswith("Sure: Call my phone.")
    c.end()


def test_a_question_says_which_key_is_yes(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["Nvidia is up. Want the news?"])
    c = Call(on)
    for k in "02":
        c.keys(k)
    assert c.keys("1") == "Nvidia is up. Want the news? Press 1 for yes, or 0 for the menu."
    from app.voice.session import SESSIONS as live_calls
    s = live_calls[c.sid]
    assert s.history[-1].text.endswith("Want the news?")                      # the hint is not part of the answer
    c.end()


@pytest.mark.parametrize("reply,yes", [("Nvidia is up. Want the news?", True), ("Should I save that?", True), ("Which stock are you curious about?", False),
                                       ("It fell. What would you like to know?", False), ("Nvidia is up 2 percent.", False)])
def test_only_a_yes_or_no_question_mentions_1(reply, yes):
    from app.voice.session import CallSession
    s = CallSession(None, "CA1", "inbound", None)
    s.uses_keys = True
    assert ("Press 1 for yes" in s._keys_hint(reply)) is yes and "0 for the menu" in s._keys_hint(reply)
    s.uses_keys = False
    assert s._keys_hint(reply) == ""
