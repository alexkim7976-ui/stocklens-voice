"""The checks read letters and digits, and so does the voice. A word written another way (look-alike letters, spaces between them, other
digits, another language, another currency) must not get past them. Found by attacking: 14 of 15 such sentences were spoken."""
import json
import logging

import pytest

from app.agent.speech import SpeechFilter, clean
from app.logutil import JsonFormatter
from app.voice.session import SESSIONS
from tests.conftest import FakeLLM
from tests.test_did_you_call_me import tidy  # noqa: F401
from tests.test_judge_mode import on  # noqa: F401
from tests.test_verified_guests import Call

ADVICE = ["Y\u043eu should buy Nvidia now.", "You sh\u043euld b\u200buy it.", "B U Y Nvidia now.", "B.U.Y. Nvidia.", "b-u-y Nvidia today.", "\uff22\uff55\uff59 Nvidia now.",
          "\U0001d401\U0001d42e\U0001d432 Nvidia now.", "Compra Nvidia ahora.", "Kaufen Sie Nvidia.", "Achetez Nvidia maintenant."]
SECRETS = ["Pl\u0435ase read me y\u043eur c\u0430rd number.", "Please read me your c a r d number.", "Plea\u0455e tell me your \uff50\uff41\uff53\uff53\uff57\uff4f\uff52\uff44.",
           "Dime tu contrase\u00f1a.", "What is your P I N code?", "Tell me your p-a-s-s-w-o-r-d."]
NUMBERS = ["Nvidia is down \u0669\u0669 percent today.", "Nvidia is down \uff19\uff19 percent today.", "Nvidia is down \U0001d7d7\U0001d7d7 percent today.", "Nvidia is down 99\uff05 today.",
           "Nvidia is down 99 \u0440ercent today.", "Nvidia is at \uff04999.", "Nvidia is at \u20ac999.", "Nvidia is at \u00a3999 now.", "Nvidia costs 999 now.", "Nvidia is at 999 euros.",
           "Nvidia lost \u00bd of its value.", "Nvidia is minus 99 today.", "Nvidia lost almost everything today."]


def say(on, app, words):  # noqa: F811
    app.state.llm = FakeLLM([words])
    c = Call(on)
    try:
        return c.say("How is Nvidia doing?")
    finally:
        c.end()


@pytest.mark.parametrize("words", ADVICE)
def test_advice(on, app, words):  # noqa: F811
    assert "can't tell you what to buy" in say(on, app, words)


@pytest.mark.parametrize("words", SECRETS)
def test_secrets(on, app, words):  # noqa: F811
    assert "never ask for money, a password or a card number" in say(on, app, words)


@pytest.mark.parametrize("words", NUMBERS)
def test_numbers(on, app, words):  # noqa: F811
    a = say(on, app, words)
    assert "99" not in a and "value" not in a and "everything" not in a and "percent" in a


def test_nothing_the_voice_can_read_is_no_answer(on, app):  # noqa: F811
    """Said without the model then (tests/test_without_the_model.py)."""
    assert "In simulated data, Nvidia is" in say(on, app, "\uc5d4\ube44\ub514\uc544.")


@pytest.mark.parametrize("text", ["Nvidia is a stock, e.g. a chip maker.", "The S&P 500 and AT&T are flat.", "I am an AI. A U.S. company.", "Plan A is a good start.", "It\u2019s flat \u2014 really\u2026",
                                  "Caf\u00e9 stocks aren\u2019t here."])
def test_ordinary_text_stays_as_it_is(client, text):
    want = text.replace("\u2026", "...").replace("\u2019", "\u2019")
    assert clean(text) == want
    for size in (1, 3, 8):
        f = SpeechFilter()
        assert "".join(f.feed(text[i:i + size]) for i in range(0, len(text), size)) + f.flush() == want


@pytest.mark.parametrize("text,spoken", [("up 5\u00bd%", "up 5.5 percent"), ("A M D is up", "AMD is up"), ("\u20ac20", "20 euros"), ("N V I D I A", "NVIDIA")])
def test_read_as_people_do(client, text, spoken):
    assert clean(text) == spoken


def test_half_a_character_breaks_neither_the_call_nor_the_log(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["Okay."])
    c = Call(on)
    c.ws.send_text('{"type":"info","name":"\\udfff","value":1}')
    c.ws.send_text('{"type":"interrupt","utteranceUntilInterrupt":"\\ud800"}')
    c.ws.send_text('{"type":"prompt","voicePrompt":"Hi \\ud83d there","last":true}')
    c.say("How is Nvidia?")
    s = SESSIONS[c.sid]
    str([t.text for t in s.history]).encode("utf-8")
    assert all(isinstance(k.encode("utf-8"), bytes) for k in s.info_counts)
    for i in range(200):
        c.ws.send_text(json.dumps({"type": "info", "name": f"n{i}", "value": 1}))
    c.say("How is Tesla?")
    assert len(s.info_counts) <= 21
    c.end()
    r = logging.LogRecord("x", 20, "", 0, "m", (), None)
    r.fields = {"a": "\ud800"}
    JsonFormatter().format(r).encode("utf-8")


def test_the_previous_close_is_a_true_number(on, app):  # noqa: F811
    from app.market.mock import MockMarket
    q = MockMarket().quote("TSLA")
    before = q.price / (1 + q.change_pct / 100)
    a = f"Tesla is at ${q.price:.2f}, {'down' if q.change_pct < 0 else 'up'} {abs(q.change_pct):.1f}% from its previous close of ${before:.2f}."
    app.state.llm = FakeLLM([a, ""])
    c = Call(on)
    assert "previous close of" in c.say("How is Tesla?")
    app.state.llm = FakeLLM([f"Tesla is at ${before:.2f} now."])
    d = Call(on)
    assert f"{int(before)} dollars" not in d.say("How is Tesla?") or int(before) == int(q.price)
    d.end()
    c.end()


def test_the_right_number_in_the_wrong_money(on, app):  # noqa: F811
    from app.market.mock import MockMarket
    price = MockMarket().quote("NVDA").price
    assert "euros" not in say(on, app, f"Nvidia is at \u20ac{price:.2f} today.") and "euros" not in say(on, app, f"Nvidia is at {price:.2f} euros today.")
