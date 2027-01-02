"""Gemini can be down, slow or out of quota in the middle of a call. The server has the prices, the alerts and the rules itself, so the
main things still work then: a price, the market, an alert read back and saved after a yes. Before this, every question got an apology."""
import asyncio

import pytest

from app import db
from app.agent import confirm
from app.agent.i18n import line
from app.market.mock import MockMarket
from app.voice.session import SESSIONS
from tests.test_judge_mode import on  # noqa: F401
from tests.test_verified_guests import Call


class Broken:
    """How a model fails: at once, in the middle of a sentence, with nothing, after a tool, or after a whole sentence."""

    def __init__(self, how):
        self.how = how

    async def stream(self, system, history, run_tool=None):
        if self.how == "half":
            yield "Nvidia is "
            yield "up by about "
        if self.how == "sentence":
            yield "That is a good question to ask. "
        if self.how == "tool":
            await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
        if self.how != "empty":
            raise RuntimeError("quota")
            yield


@pytest.fixture(params=["at once", "half", "empty"])
def call(on, app, request):  # noqa: F811
    app.state.llm = Broken(request.param)
    c = Call(on)
    yield c
    c.end()


def saved(c):
    return [(a["symbol"], a["direction"], a["threshold_pct"]) for a in asyncio.run(db.list_alerts(SESSIONS[c.sid].user_id))]


def moved(symbol):
    return f"{float(f'{abs(MockMarket().quote(symbol).change_pct):.1f}'):g} percent today"


@pytest.mark.parametrize("words,symbols", [("How is Nvidia doing?", ["NVDA"]), ("What's the price of Tesla?", ["TSLA"]), ("Compare Nvidia and AMD", ["NVDA", "AMD"]),
                                           ("How is the market today?", ["SPY", "QQQ"]), ("Why is Apple moving?", ["AAPL"])])
def test_a_price_is_told_from_the_data(call, words, symbols):
    said = call.say(words)
    assert "simulated" in said and "trouble" not in said
    for s in symbols:
        assert moved(s) in said, said
    assert ("all I can tell" in said) == (words.startswith(("Why", "Compare")))          # no more than it knows


def test_an_alert_is_read_back_and_saved_only_after_a_yes(call):
    said = call.say("Alert me if Nvidia drops 5 percent")
    assert "Nvidia falls 5 percent" in said and said.rstrip().endswith("?") and saved(call) == []
    assert "Nvidia falls 5 percent" in call.say("Yes")
    assert saved(call) == [("NVDA", "down", 5)]
    assert "1 alert" in call.say("What alerts do I have?")


def test_and_a_no_saves_nothing(call):
    call.say("Call me when Apple goes up by three percent")
    call.say("No")
    assert saved(call) == []


def test_what_it_cannot_do_it_says_and_offers_what_it_can(call):
    first, second = call.say("What do you think about the weather?"), call.say("Tell me something nice")
    assert first.endswith(line("fallback")) or "ask that again" in first
    assert "how a stock is doing" in second and "0" in second
    assert "Press 1" in call.keys("0")


def test_half_a_sentence_is_not_left_hanging(on, app):  # noqa: F811
    app.state.llm = Broken("half")
    c = Call(on)
    said = c.say("Tell me something nice")
    assert said.endswith((".", "?")) and "ask that again" in said
    c.end()


def test_a_whole_sentence_is_an_answer(on, app):  # noqa: F811
    app.state.llm = Broken("sentence")
    c = Call(on)
    assert c.say("Tell me something nice").strip() == "That is a good question to ask."
    c.end()


def test_a_change_the_model_prepared_before_it_failed_is_read_out_whole(on, app):  # noqa: F811
    app.state.llm = Broken("tool")
    c = Call(on)
    said = c.say("Alert me if Nvidia drops 5 percent")
    assert "Nvidia falls 5 percent" in said and said.endswith("?")
    c.say("Yes")
    assert saved(c) == [("NVDA", "down", 5)]
    c.end()


def test_when_the_model_is_back_nothing_is_different(on, app):  # noqa: F811
    from tests.conftest import FakeLLM
    app.state.llm = Broken("at once")
    c = Call(on)
    c.say("Tell me something nice")
    SESSIONS[c.sid].llm = FakeLLM(["All good."])
    assert c.say("Tell me something nice") == "All good."
    SESSIONS[c.sid].llm = Broken("at once")
    assert c.say("Tell me something nice") == line("fallback")                            # counted from the start again
    c.end()


@pytest.mark.parametrize("words,want", [
    ("Alert me if Nvidia drops 5 percent", ("down", 5, "nvidia")), ("Please call me when Apple goes up by three percent", ("up", 3, "apple")),
    ("Can you tell me if Tesla falls 2.5% or more today?", ("down", 2.5, "tesla")), ("Set an alert for when Microsoft rises ten percent", ("up", 10, "microsoft")),
    ("Let me know if it drops 4 percent", ("down", 4, None)),
    ("Did Nvidia drop 5 percent?", None), ("Don't alert me if Nvidia drops 5 percent", None), ("Alert me if Nvidia drops to 100 dollars", None),
    ("Alert me if Nvidia drops 5 percent more than the market", None), ("Delete my alert if Nvidia drops 5 percent", None), ("", None), (None, None),
])
def test_what_counts_as_a_plain_alert(words, want):
    assert confirm.classify_alert(words) == want
