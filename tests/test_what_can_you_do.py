"""\"What can you do?" Three things to say, as exact words that work, chosen by what this caller hasn't tried yet; then a short
"Next, try" after they tried one. Written before the code."""
import asyncio
import re

import pytest

from app import db, fiction
from app.agent.confirm import (classify_another, classify_call_later, classify_called_me, classify_catch_up, classify_help, classify_mistake,
                               classify_practice, classify_receipt, classify_safe_words, classify_show_me, classify_since_when, classify_speed)
from app.agent.glossary import asked_term
from app.agent.router import plan
from app.config import get_settings
from app.voice import guide
from app.voice.session import SESSIONS
from tests.conftest import FakeLLM
from tests.test_did_you_call_me import tidy  # noqa: F401
from tests.test_judge_mode import on  # noqa: F401
from tests.test_no_dead_air import Pickup
from tests.test_slower import ask, read
from tests.test_verified_guests import OWNER, Call, verify


@pytest.mark.parametrize("said,want", [
    ("What can you do?", "ask"), ("What can I ask you?", "ask"), ("what can I say", "ask"), ("Help", "ask"), ("Help me please", "ask"), ("How does this work?", "ask"),
    ("What should I say?", "ask"), ("I don't know what to ask", "ask"), ("Give me some examples", "ask"), ("What are my options?", "ask"), ("Um, what do I do now?", "ask"),
    ("What do you do?", "ask"), ("What is this?", "ask"), ("Who are you?", "ask"), ("What is StockLens?", "ask"), ("What can I try?", "ask"),
    ("What else can you do?", "more"), ("What else can I ask?", "more"), ("Anything else I can try?", "more"), ("What else?", "more"), ("More examples please", "more"),
    ("What now?", "more"), ("What's next?", "more"),
    ("What can Nvidia do?", None), ("What is an ETF?", None), ("How does this stock work?", None), ("Help me with Nvidia", None), ("What do you think?", None),
    ("", None), ("What should I buy?", None), ("Nothing else", None), ("Can you help me set an alert?", None), ("What is it doing?", None), ("What happened?", None),
])
def test_what_counts(said, want):
    assert classify_help(said) == want


def phrases(text):
    """What it tells people to say."""
    return re.findall(r"(?:say: |Or: |try: )([A-Z][^.?]*[.?])", text)


def works(phrase):
    p = fiction.from_fiction(phrase)
    return bool(plan(p, ["NVDA"]) or classify_show_me(p) or classify_called_me(p) or classify_since_when(p) or asked_term(p) or classify_speed(p)
                or classify_practice(p) or classify_mistake(p) or classify_receipt(p) or classify_call_later(p) or classify_another(p) or classify_catch_up(p) or classify_safe_words(p)
                or re.match(r"(Call my phone|Alert me if \w+(?: \w+)? drops 5 percent|Call me tomorrow at 10|Run the \w+(?: \w+)? demo)", p))


@pytest.mark.parametrize("made_up", [False, True])
def test_everything_it_suggests_works(made_up, monkeypatch, client):
    monkeypatch.setattr(get_settings(), "fictional_companies", made_up)
    seen = set()
    for steps in (guide.VISITOR, guide.ON_AN_ALERT, guide.OWNER):
        for key in steps:
            for stock in ("NVDA", "TSLA", "GOOGL"):
                p = guide.phrase(key, stock)
                assert works(p), p
                assert not made_up or "Nvidia" not in p and "Tesla" not in p
            seen.add(key)
    assert len(seen) >= 12


@pytest.fixture
def c(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["It is a quiet day. "])
    return Call(on)


def test_a_new_caller_hears_three(c):
    said = ask(c, "What can you do?")[0]
    assert "simulated" in said and phrases(said) == ["How is Nvidia doing?", "Alert me if Tesla drops 5 percent.", "Show me."]
    assert not said.endswith("?") and len(said.split()) < 60


def test_what_else_gives_others_and_never_runs_out(c):
    first = phrases(ask(c, "What can you do?")[0])
    second = phrases(ask(c, "What else?")[0])
    assert len(second) == 3 and not set(first) & set(second)
    for _ in range(6):
        assert len(phrases(ask(c, "What else can you do?")[0])) == 3


def test_what_they_did_is_not_suggested(c):
    ask(c, "How is Apple?")
    said = phrases(ask(c, "What can you do?")[0])
    assert "How is Nvidia doing?" not in said and "How is Apple doing?" not in said and len(said) == 3
    assert any("Apple" in p for p in phrases(ask(c, "What else?")[0]) + said)       # about what they talked about


def test_next_try(c):
    ask(c, "What can you do?")
    said = ask(c, "How is Nvidia doing?")[0]
    assert said.startswith("It is a quiet day.") and len(phrases(said)) == 1
    follow = phrases(said)[0]
    assert follow != "How is Nvidia doing?"
    assert "Next" not in ask(c, "What about Apple?")[0]                             # nothing new was tried
    said = [ask(c, t)[0] for t in ("Compare Nvidia and AMD", "Why did it move?", "Let me know if Tesla drops", "Run the Nvidia demo", "Call me tomorrow at 10")]
    assert ["Next, try" in s for s in said] == [True, False, False, False, False]   # twice at most, on the whole call


def test_not_after_a_question(c, app):
    c2 = c
    app.state.llm.chunks = ["It is quiet. Want the news?"]
    ask(c2, "What can you do?")
    assert "Next" not in ask(c2, "How is Nvidia doing?")[0]


def test_not_for_someone_who_never_asked(c):
    assert "Next" not in ask(c, "How is Nvidia doing?")[0]


def test_yes_to_the_suggestion_does_it(c):
    ask(c, "What can you do?")
    said = ask(c, "Show me")
    read(c.ws)
    said = ask(c, "How is Nvidia doing?")[0]
    follow = phrases(said)[0]
    ask(c, "Yes")
    heard = SESSIONS[c.sid].last_user_text.text
    assert heard == follow


def test_a_change_that_waits_is_dropped_first(on, app):  # noqa: F811
    c = Call(on)
    ask(c, "Alert me if Nvidia drops 5 percent")
    said = ask(c, "Help")[0]
    assert said.startswith("Okay, nothing was saved.")
    ask(c, "Yes")
    assert c.ws.portal.call(db.list_alerts, SESSIONS[c.sid].user_id) == []


def test_on_an_alert_call(client, app, owner_alert):
    p = Pickup(client, app)
    p.verdict("human")
    p.reply()
    p.send(type="prompt", voicePrompt="What can I say?", last=True)
    said = p.reply()
    assert phrases(said) == ["Why did Nvidia move?", "Call me back in 10 minutes.", "Call me again if it drops another 2 percent."]


def test_the_owner_and_a_verified_guest(on, monkeypatch):  # noqa: F811
    g, _ = verify(on)
    said = ask(g, "What can you do?")[0] + ask(g, "What else?")[0] + ask(g, "What else?")[0]
    assert "Show me" not in said and "Call my phone" not in said                    # they have the real thing
    monkeypatch.setattr(get_settings(), "owner_pin", "4821")
    o = Call(on, frm=OWNER)
    assert "PIN accepted" in o.keys("4821")
    assert "Run the Nvidia demo." in phrases(ask(o, "What can you do?")[0])


def test_no_real_calls_offered_where_there_are_none(on):  # noqa: F811
    w = Call(on, frm="client:web-1")
    assert not any("Call my phone" in ask(w, "What else?")[0] for _ in range(5))


def test_the_keypad_people(c):
    c.ws.send_text('{"type": "dtmf", "digit": "0"}')
    read(c.ws)
    assert SESSIONS[c.sid].uses_keys
    ask(c, "Help")
    assert not SESSIONS[c.sid].menu


def test_said_again(c):
    said = ask(c, "What can you do?")[0]
    assert ask(c, "Say that again")[0] == said and SESSIONS[c.sid].turns == 0


def test_nothing_is_left_over():
    asyncio.run(asyncio.sleep(0))
    assert set(guide.VISITOR) & set(guide.ON_AN_ALERT) and "phone" not in guide.ON_AN_ALERT
