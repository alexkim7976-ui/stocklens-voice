"""Found by attacking it on December 29. The safe words are said by us only, hidden on screens and kept from the model. But the
person may say them too ("Yes, lucky kettle, that's right"), and speech recognition may put a comma between them. And a phone
number or a code that somebody says must not end up in a video. Written before the fix."""
import re
import time

import pytest

from app import live
from app.voice.session import SESSIONS
from tests.conftest import FakeLLM
from tests.test_hold_on import tidy  # noqa: F401
from tests.test_judge_mode import on  # noqa: F401
from tests.test_slower import ask
from tests.test_verified_guests import Call

ADMIN = {"Authorization": "Bearer " + "a" * 32}


@pytest.fixture
def c(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["All right."])
    call = Call(on)
    ask(call, "Hello there")
    call.llm = app.state.llm
    SESSIONS[call.sid].private_words = {"lucky kettle"}
    live.start(call.sid, "alert", "")                                        # as on the owner's own call
    yield call
    live.end(call.sid)


def shown(c):
    return " | ".join(x["text"] for lines in (live.stage()["lines"], *(s["lines"] for s in live.snapshot())) for x in lines)


@pytest.mark.parametrize("said", ["Yes, lucky kettle, that's right", "Lucky, kettle.", "LUCKY... KETTLE!", "lucky-kettle", "lucky  \n kettle", "“Lucky” “kettle”"])
def test_the_safe_words_as_the_caller_says_them(c, said):
    ask(c, said + " How is Apple?")
    assert not re.search(r"lucky\W+kettle", shown(c), re.I) and "(hidden)" in shown(c)
    assert not re.search(r"lucky\W+kettle", str(c.llm.calls), re.I) and "(safe words)" in str(c.llm.calls[-1])


def test_one_of_the_words_alone_is_an_ordinary_word(c):
    ask(c, "I feel lucky, how is Apple?")
    assert "lucky" in shown(c) and "lucky" in str(c.llm.calls[-1])


@pytest.mark.parametrize("said,secret", [
    ("Call me on +1 202 555 0123 please", "555"), ("It's 202-555-0123", "555"), ("(202) 555 0123", "0123"), ("202.555.0123", "0123"),
    ("My code is 482913", "482913"), ("four eight two nine one three", "eight two"), ("4 8 2 9 1 3", "8 2"), ("oh one oh, five five five five", "five five"),
    ("+82 10 5555 1234", "5555"),
])
def test_numbers_and_codes_that_somebody_says(c, said, secret):
    ask(c, said)
    assert secret not in shown(c) and "(number)" in shown(c)


@pytest.mark.parametrize("said", ["Nvidia is at 135.08 dollars", "It costs 1,301.50 dollars", "Alert me at 9000 dollars", "the S and P 500 is up 0.7 percent", "2026", "call me back in 10 minutes",
                                  "one or two of three", "It went from 1301.50 to 1171.35"])
def test_prices_stay_readable(c, said):
    ask(c, said)
    assert said in shown(c)


def test_visitors_still_read_their_own_words():
    live.start("CAown", "inbound", "", key="k" * 32)
    live.caller("CAown", "My code is 482913")
    try:
        assert "482913" in str(live.for_page("k" * 32)["lines"]) and "482913" not in str(live.snapshot()) + str(live.stage())
    finally:
        live.end("CAown")


def test_a_number_that_comes_in_pieces():
    live.start("CAown", "alert", "")
    try:
        for piece in ("I heard 202 ", "555 ", "0123."):
            live.agent("CAown", 1, piece)
        assert "555" not in str(live.stage())
    finally:
        live.end("CAown")


def test_no_sentence_makes_it_slow():
    from app.live import without_numbers
    for bad in ("1 " * 1000, "one " * 500, "+" * 2000, "1.1" * 660, "(" * 2000, "1-(" * 660, "nine-" * 400 + "x"):
        t = time.perf_counter()
        without_numbers(bad)
        assert time.perf_counter() - t < 0.05


@pytest.mark.parametrize("path", ["/admin/stats/", "/admin/stage/", "/call/", "/status/"])
def test_no_redirect_to_an_address_a_stranger_chose(client, path):
    r = client.get(path, headers={"Host": "evil.example"}, follow_redirects=False)
    assert r.status_code == 404 and "evil.example" not in str(r.headers)
