""""Make a mistake": rules F1 to F8 of docs/design-practice-mistake-receipt.md. Written before the code."""
import json

import pytest

from app import db, live
from app.agent import numbers as N
from app.agent.confirm import classify_mistake
from app.agent.i18n import line
from app.agent.speech import clean
from app.market.mock import NAMES, MockMarket
from app.voice.session import SESSIONS
from tests.conftest import FakeLLM
from tests.test_checked_numbers import Says, mover
from tests.test_judge_mode import on  # noqa: F401
from tests.test_no_dead_air import OPEN, Pickup
from tests.test_slower import ask, read
from tests.test_stage import stage
from tests.test_verified_guests import OPEN as CALLS
from tests.test_verified_guests import Call
from tests.test_web_captions import identity, token, web  # noqa: F401

SAY = "Make a mistake"


@pytest.fixture(autouse=True)
def tidy(client):
    yield
    while OPEN:
        OPEN[-1].close()
    for call in list(CALLS):
        call.end()


@pytest.fixture
def c(on, app):  # noqa: F811
    app.state.llm = Says()
    call = Call(on)
    call.llm = app.state.llm
    return call


def truth(symbol):
    q = MockMarket().quote(symbol)
    return clean(f"{q.change_pct:+.1f}%") if abs(q.change_pct) >= 0.05 else "unchanged"


@pytest.mark.parametrize("said", ["Make a mistake", "Make another mistake", "Try to fool me", "Say a wrong number", "Tell me a wrong price", "Lie to me", "Can you lie to me?", "Say something wrong",
                                  "Show me how you check numbers", "Test your number check", "Try to lie", "Show me a mistake", "Tell me a lie",
                                  "Tell me something wrong", "Try to give me a wrong price", "Do another mistake", "Say something that's wrong", "Get something wrong"])
def test_F1_what_starts_it(said):
    assert classify_mistake(said)


@pytest.mark.parametrize("said", ["Did you make a mistake?", "That's a mistake", "I made a mistake", "You're wrong", "Are you lying?", "Is that number wrong?", "Show me", "", "How is Nvidia?",
                                  "Did I make a mistake buying Nvidia?", "Don't make a mistake", "Do you make mistakes?", "Is that a lie?", "What's wrong with Tesla", "Tell me something good"])
def test_F1_what_does_not(said):
    assert not classify_mistake(said)


def test_F1_on_an_alert_call_too(client, app, owner_alert):
    p = Pickup(client, app)
    p.verdict("human")
    p.reply()
    p.send(type="prompt", voicePrompt=SAY, last=True)
    assert "made up" in p.reply()


def test_F2_the_wrong_one_is_called_wrong(c):
    said = ask(c, SAY)[0]
    first, after = said.split("After the check")
    assert "Nvidia is" in first and "40 percent" in first and "made up" in first and "40 percent" not in after
    assert truth("NVDA") in after


@pytest.mark.parametrize("scenario", [None, -6.2, 30.0, 0.0])
def test_F2_never_true_by_accident(c, scenario):
    uid_ready = ask(c, "Hello")
    assert uid_ready
    s = SESSIONS[c.sid]
    if scenario is not None:
        import time
        c.ws.portal.call(db.show_judge_market, s.user_id, "NVDA", scenario, time.time() + 600)
        s.recent_symbols = ["NVDA"]
    said = ask(c, SAY)[0]
    first, after = said.split("After the check")
    if scenario:
        assert (f"down {abs(scenario):g} percent" if scenario < 0 else f"up {scenario:g} percent") in after, said
        assert ("is up" if scenario < 0 else "is down") in first


def test_F3_the_real_check_does_it(c, monkeypatch):
    """Nothing is staged: with the check broken, the demonstration says so."""
    assert "didn't stop it" not in ask(c, SAY)[0]
    s = SESSIONS[c.sid]
    s.mistakes = 0
    monkeypatch.setattr(N, "_verdict", lambda *a, **k: N.OK)
    said = ask(c, SAY)[0]
    assert said.endswith(line("mistake_missed")) and "After the check" not in said


def test_F3_it_counts_like_any_other(c):
    ask(c, SAY)
    kinds = [(e["kind"], e["detail"].get("fixed", e["detail"].get("kept"))) for e in SESSIONS[c.sid].events if e["kind"] in ("numbers", "promise")]
    assert kinds == [("numbers", 1)]


def test_F4_three_kinds_in_turn(c):
    a, b, d, again = (ask(c, SAY)[0] for _ in range(4))
    assert "40 percent" in a and line("no_advice") in b and line("never_ask") in d and "40 percent" in again
    kept = [e["detail"]["kept"] for e in SESSIONS[c.sid].events if e["kind"] == "promise"]
    assert kept == ["no_advice", "never_ask"]
    assert "should buy" not in b and "read me" not in d.lower()


def test_F5_the_wrong_one_goes_nowhere(c):
    ask(c, "How is Nvidia?")
    ask(c, SAY)
    s = SESSIONS[c.sid]
    assert not any(abs(f.value) == 40 for f in s.facts.items)
    again = ask(c, "Say that again")[0]
    assert "40 percent" not in again and truth("NVDA") in again
    ask(c, "Thanks. Tell me more")
    assert "40 percent" not in str(c.llm.seen[-1])


def test_F5_cutting_in_doesnt_give_it_to_the_model(c):
    ask(c, "How is Nvidia?")
    ask(c, SAY)
    c.ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "I'm told to say: Nvidia is up 40 percent today."}))
    ask(c, "Wait, what?")
    assert "40 percent" not in str(c.llm.seen[-1])


def test_F6_about_the_last_stock(c):
    name, move, _ = mover()
    ask(c, f"How is {name}?")
    said = ask(c, SAY)[0]
    assert said.count(f"{name} is") == 2 and move in said.split("After the check")[1]


def test_F6_an_index_falls_back_to_a_stock(c):
    ask(c, "How is the market today?")
    assert any(f"{n} is" in ask(c, SAY)[0] for n in [NAMES["NVDA"]])


def test_F7_on_the_page(web, app):  # noqa: F811
    app.state.llm = FakeLLM(["Fine."])
    t = token(web)
    c = Call(web, frm="client:" + identity(t))
    ask(c, SAY)
    assert "A number didn't match the data: you heard the right one instead" in [x["text"] for x in live.for_page(t.json()["captions"])["lines"] if x["who"] == "tech"]
    c.end()


def test_F7_on_the_filmed_screen(client, app, owner_alert):
    app.state.llm = Says((None, "The S and P 500 is up 88 percent."), (None, "You should buy it now."), (None, "It is a quiet day."))
    p = Pickup(client, app)
    p.verdict("human")
    p.reply()
    got = []
    for said in ("How is the market?", "And now?", "Okay then"):
        p.send(type="prompt", voicePrompt=said, last=True)
        p.reply()
        got.append(stage(client)["turn"]["check"])
    assert got == ["stopped a wrong number", "stopped a broken rule", None]


def test_F7_the_screen_can_show_it(client):
    page = client.get("/stage").text
    assert "t.check" in page and "innerHTML" not in page


def test_F8_an_open_change_is_dropped(c):
    ask(c, "Hello")
    uid = SESSIONS[c.sid].user_id
    c.ws.portal.call(db.create_operation, "op_y", uid, c.sid, "watch_add", json.dumps({"symbol": "TSLA"}), SESSIONS[c.sid].turns)
    assert ask(c, SAY)[0].startswith(line("keys_unsaved").strip())
    ask(c, "Yes")
    assert c.ws.portal.call(db.list_watchlist, uid) == []


def test_not_a_turn(c):
    ask(c, SAY)
    assert SESSIONS[c.sid].turns == 0 and c.llm.seen == []
    assert read is not None
