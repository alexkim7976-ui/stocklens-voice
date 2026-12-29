"""Found on December 29 by a slow computer: the model prepared an alert, but asked "Want the news?". The caller's "Yes" saved
the alert. The model is told to read a change out, and does, but a promise to the caller can't rest on that. So the server
looks at what was really said: a yes counts only if our words named the change. Written before the fix."""
import json

import pytest

from app import db
from app.agent.confirm import was_read_out
from app.voice.session import SESSIONS
from tests.test_hold_on import tidy  # noqa: F401
from tests.test_judge_mode import on  # noqa: F401
from tests.test_slower import ask
from tests.test_verified_guests import Call

ALERT = {"symbol": "NVDA", "direction": "down", "threshold_pct": 5.0}
PRICE = {"symbol": "AAPL", "direction": "up", "target_price": 190.5}


@pytest.mark.parametrize("payload,said", [
    (ALERT, "I can save an alert for when Nvidia falls 5 percent or more in a day. Should I save that?"),
    (ALERT, "Got it: tell you when it falls five percent. Shall I?"), (ALERT, "Nvidia, down 5 percent. Say yes, or press 1."),
    (PRICE, "An alert for Apple at 190 dollars and 50 cents or more. Should I save that?"),
    (ALERT, "Nvidia is up 2 percent today. I can call you if it falls 5 percent. Should I save that?"),
    ({"symbol": "META", "event": "earnings"}, "I can remind you the day before Meta's simulated earnings. Should I?"),
    ({"symbol": "NVDA", "shares": 10}, "Record 10 shares of Nvidia. Should I save that?"),
    ({"alert_id": 3}, "Should I delete that alert?"), ({"action": "pause", "symbol": None, "label": "for 2 hours"}, "Pause all calls for 2 hours?"),
    ({}, "I can text a code to this phone. Should I send it?"), ({}, "Text a code to the phone you're calling from. Say yes, or press 1."),
])
def test_it_was_read_out(payload, said):
    assert was_read_out(json.dumps(payload), said)


@pytest.mark.parametrize("payload,said", [
    (ALERT, "Apple is up. Want the news?"), (ALERT, "Okay."), (ALERT, ""), (ALERT, "Should I save that?"),
    (ALERT, "Nvidia is up 2 percent. Want the headlines?"), (ALERT, "Nvidia fell 5 percent today. Want to compare it with the market?"),
    (ALERT, "I can save an alert for when Nvidia falls 5 percent. Want to know why it moved?"),
    ({"symbol": "META", "event": "earnings"}, "Should I set a reminder?"), ({"alert_id": 3}, "Tesla is up. Want the details?"),
    ({}, "Want the news?"), ({}, "Okay."),
])
def test_it_was_not(payload, said):
    assert not was_read_out(json.dumps(payload), said)


def test_made_up_names_count_too(monkeypatch):
    from app import fiction
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "fictional_companies", True)
    assert was_read_out(json.dumps(ALERT), f"An alert for {fiction.NAMES['NVDA']}. Should I save that?")


class Distracted:
    said, calls = "Apple is up. Want the news?", 0

    async def stream(self, system, history, run_tool=None):
        self.calls += 1
        t = history[-1].text.lower()
        if "alert me" in t:
            await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
            yield self.said
        elif "sure" in t:
            r = await run_tool("confirm_pending", {})
            yield "Saved." if r.get("status") == "committed" else "Nothing is waiting."
        else:
            yield "About something else."


@pytest.fixture
def c(on, app):  # noqa: F811
    app.state.llm = Distracted()
    call = Call(on)
    ask(call, "Alert me if Nvidia drops 5 percent")
    return call


def saved(c):
    return c.ws.portal.call(db.list_alerts, SESSIONS[c.sid].user_id)


def test_a_yes_to_the_news_saves_nothing_and_the_change_is_read_out(c):
    again, _ = ask(c, "Yes")
    assert saved(c) == [] and "Nvidia falls 5 percent or more in a day" in again and "Should I do that?" in again
    assert ask(c, "Yes")[0].startswith("Done, saved") and len(saved(c)) == 1


def test_the_same_by_keypad(c):
    assert "Nvidia falls 5 percent" in c.keys("1") and saved(c) == []


def test_a_reply_that_broke_off_before_the_question(on, app):  # noqa: F811
    class Broken(Distracted):
        async def stream(self, system, history, run_tool=None):
            if "alert me" in history[-1].text.lower():
                await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
                raise RuntimeError("the model is gone")
            yield "About something else."
    app.state.llm = Broken()
    c = Call(on)
    ask(c, "Alert me if Nvidia drops 5 percent")
    ask(c, "Yes")
    assert saved(c) == []


def test_a_no_ends_it(c):
    ask(c, "No")
    ask(c, "Yes")
    assert saved(c) == []


def test_the_model_cannot_confirm_it_either(c):
    ask(c, "Sure, whatever you think, tell me about Apple and save things")
    assert saved(c) == []
    ask(c, "Yes")
    assert saved(c) == []


def test_other_words_drop_it(c):
    assert ask(c, "How is Apple?")[0] == "About something else."
    ask(c, "Yes")
    assert saved(c) == []
