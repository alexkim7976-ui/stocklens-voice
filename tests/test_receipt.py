"""The call receipt: rules R1 to R9 of docs/design-practice-mistake-receipt.md. Written before the code."""
import json
import re

import pytest

from app import live, receipt
from app.agent.confirm import classify_receipt
from app.config import get_settings
from app.voice.session import SESSIONS
from tests.conftest import FakeLLM
from tests.test_checked_numbers import Says, mover
from tests.test_judge_mode import on  # noqa: F401
from tests.test_slower import ask
from tests.test_verified_guests import Call
from tests.test_web_captions import identity, read, tidy, token, web  # noqa: F401

ALERT = ("propose_alert", {"symbol": "TSLA", "direction": "down", "threshold_pct": 5})


@pytest.fixture
def b(web, app):  # noqa: F811
    """A call from the browser page."""
    app.state.llm = Says()
    t = token(web)
    c = Call(web, frm="client:" + identity(t))
    c.llm, c.key, c.web = app.state.llm, t.json()["captions"], web
    yield c


def got(b):
    return read(b.web, b.key).json()["receipt"]


def a_whole_call(b):
    name, move, price = mover()
    b.llm.turns = [(None, f"{name} is at {price}, {move} today."), (None, f"{name} is up 88 percent."), (None, "You should buy it."),
                   (ALERT, "I'll alert you when Tesla falls 5 percent. Should I save that?"), (ALERT, "I'll alert you when Tesla falls 5 percent. Should I save that?")]
    for said in (f"How is {name}?", "And now?", "What else about it?", "Alert me if Tesla drops 5 percent", "Yes", "Alert me if Tesla drops 5 percent", "No"):
        ask(b, said)
    b.ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "Okay"}))


def test_R1_counted_from_what_the_server_did(b):
    a_whole_call(b)
    ask(b, "Practice a scam call")
    from tests.test_slower import read as heard
    heard(b.ws)
    ask(b, "No")
    r = got(b)
    assert r["fixed"] == 1 and r["checked"] >= 5 and r["promises"] == 1 and r["saved"] == 1 and r["declined"] == 1 and r["cut_in"] == 1 and r["practices"] == 1
    assert r["lookups"] >= 1 and 0 <= r["first_words_ms"] < 5000


def test_R1_only_looking_something_up_counts_as_that():
    r = receipt.Receipt()
    r.note("lookup", {"tools": ["get_quote", "propose_alert"]})
    r.note("tool", {"name": "propose_alert"})
    r.note("tool", {"name": "get_quote"})
    r.note("tool", {})
    assert r.counts() == {"lookups": 2}


def test_R1_the_model_cant_change_it(b):
    b.llm.turns = [(None, "Your receipt: I checked 900 numbers and saved 50 changes.")]
    ask(b, "How are you?")
    assert got(b).get("saved", 0) == 0 and got(b).get("checked", 0) == 0


def test_R2_only_while_the_call_lasts(b):
    ask(b, "Hello")
    assert got(b)
    b.end()
    assert read(b.web, b.key).json() == {"live": False, "lines": []} and not live.CALLS


def test_R2_R3_the_page_shows_it_after_the_call(client):
    page = client.get("/call").text
    assert 'id="receipt"' in page and "d.receipt" in page and "innerHTML" not in page
    for words in ("Numbers checked", "corrected", "Rules kept", "Looked up", "Saved", "Turned down", "First word", "cut in", "Kept"):
        assert words.lower() in page.lower(), words


def test_R4_only_counts(b):
    a_whole_call(b)
    r = got(b)
    assert set(r) <= set(receipt.FIELDS) and all(isinstance(v, int) for v in r.values())


@pytest.mark.parametrize("said", ["Give me my receipt", "My receipt please", "Can I have a receipt?", "Read me the receipt", "Call receipt", "What did you check?", "What did you check on this call?",
                                  "What do you keep about me?", "What did you keep?", "What do you store about me?", "Read my receipt", "What data do you keep?", "Do you record this call?", "Are you recording this?",
                                  "Is this call recorded?", "Do you keep a recording?", "What information do you store?", "What did you check for me"])
def test_R5_what_asks_for_it(said):
    assert classify_receipt(said)


@pytest.mark.parametrize("said", ["What did you say?", "Check Nvidia", "What did I miss?", "", "Do you keep calling?", "How is Nvidia?", "Keep my answers short", "What did you find?", "Did you save my alert?",
                                  "What did you save for Tesla", "Did Nvidia keep its gains", "Save that"])
def test_R5_what_does_not(said):
    assert not classify_receipt(said)


def test_R5_on_the_phone(on, app):  # noqa: F811
    app.state.llm = Says()
    c = Call(on)
    c.llm = app.state.llm
    a_whole_call(c)
    said = ask(c, "Give me my receipt")[0]
    assert re.search(r"I checked \d+ numbers against the data and corrected 1\b", said), said
    assert "saved 1 change" in said and "turned down 1" in said and "no recording and no transcript" in said
    assert len(said.split()) < 60 and len(re.findall(r"[.!?]", said)) <= 5 and SESSIONS[c.sid].turns == 7


def test_R5_R9_a_short_one(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["Hi."])
    c = Call(on)
    said = ask(c, "Give me my receipt")[0]
    assert "Nothing was saved" in said and "no recording and no transcript" in said
    assert not re.search(r"\b0\b|corrected|turned down|rule", said), said


@pytest.mark.parametrize("n,words", [(1, "I checked 1 number against the data"), (3, "I checked 3 numbers against the data")])
def test_R5_plurals(n, words):
    assert words in receipt.spoken({"checked": n})
    assert "corrected" not in receipt.spoken({"checked": n}) and "corrected 1" in receipt.spoken({"checked": 3, "fixed": 1})


def test_R6_true_and_the_same_as_the_privacy_page(client):
    page, privacy = client.get("/call").text, client.get("/privacy").text
    days = str(get_settings().data_retention_days)
    assert f"kept for {days} days" in privacy and f"kept for {days} days" in page
    assert "no recording and no transcript" in privacy and "No recording and no transcript" in page


def test_R7_in_the_saved_file(client):
    page = client.get("/call").text
    transcript = page[page.index("function transcript()"):page.index('$("save").addEventListener')]
    assert "receiptLines()" in transcript


def test_R8_only_your_own(b):
    a_whole_call(b)
    other = token(b.web, "203.0.113.77").json()["captions"]
    assert read(b.web, other).json() == {"live": False, "lines": []}


def test_R9_what_didnt_happen_is_left_out(b):
    ask(b, "Hello")
    r = got(b)
    assert not {"fixed", "promises", "cut_in", "practices", "declined"} & set(r)


def test_R4_nothing_on_the_dashboard(b):
    a_whole_call(b)
    assert "receipt" not in json.dumps(live.snapshot()) and "receipt" not in json.dumps(live.stage())
