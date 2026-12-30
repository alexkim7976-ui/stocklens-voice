"""Practice a scam call: rules S1 to S10 of docs/design-practice-mistake-receipt.md. Written before the code."""
import asyncio
import json
import re
import time

import pytest

from app import db, live
from app.agent.confirm import classify_opt_out, classify_practice, classify_show_me
from app.agent.i18n import line
from app.voice import practice
from app.voice.session import SESSIONS
from tests.conftest import FakeLLM
from tests.test_judge_mode import on  # noqa: F401
from tests.test_no_dead_air import OPEN, Pickup
from tests.test_slower import ask, read
from tests.test_verified_guests import CODE, Call, verify
from tests.test_verified_guests import OPEN as CALLS
from tests.test_web_captions import identity, token, web  # noqa: F401

START = "Practice a scam call"


@pytest.fixture(autouse=True)
def tidy(client):
    yield
    while OPEN:
        OPEN[-1].close()
    for call in list(CALLS):
        call.end()


def begin(c):
    """The introduction, then the scammer."""
    return ask(c, START)[0], read(c.ws)[0]


@pytest.fixture
def c(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["It is a quiet day."])
    return Call(on)


# ---------------- S1: when it starts ----------------

@pytest.mark.parametrize("said", ["Practice a scam call", "practice a scam call please", "Let's practice a scam call", "Scam practice", "Can we practice a scam call?",
                                  "Teach me about scam calls", "How do I spot a scam call?", "What does a scam call sound like?", "Show me a scam call", "Test me with a scam call",
                                  "Practice again", "Another practice", "Can you pretend to be a scammer?", "Pretend to be a scam caller", "Do a scam call", "Let's do a scam call",
                                  "Run a scam drill", "I want to try the scam practice", "Can you teach me how to spot a scam", "Play a scam caller", "Start the practice",
                                  "Do the scam practice again",  "Give me a fake scam call", "I want to practice spotting scams"])
def test_S1_what_starts_it(said):
    assert classify_practice(said)


@pytest.mark.parametrize("said", ["Is this a scam?", "I got a call, was it a scam?", "Show me", "How is Nvidia?", "What is a stock scam?", "This is a scam", "Call me", "", "Practice",
                                  "Did you just call me?", "Alert me if Nvidia drops 5 percent", "Again", "Report a scam", "I was scammed", "Is Nvidia a scam", "How do I report a scam call",
                                  "Did I get a scam call", "Do you practice trading", "Try again", "Do it again"])
def test_S1_what_does_not(said):
    assert not classify_practice(said)


def test_S1_not_mixed_up_with_show_me():
    assert not classify_show_me("Show me a scam call") and classify_show_me("Show me a demo")


def test_S1_not_on_a_call_that_we_placed(client, app, owner_alert):
    p = Pickup(client, app)
    p.verdict("human")
    p.reply()
    p.send(type="prompt", voicePrompt=START, last=True)
    assert p.reply() == line("practice_not_here")


# ---------------- S2, S3: what is said first, and the scripts ----------------

def test_S2_it_says_what_it_is(c):
    intro, scam = begin(c)
    for part in ("practice", "scam caller", "isn't kept", "real number", "stop"):
        assert part in intro.lower(), part
    assert scam == practice.SCRIPTS[0].opening


def test_S3_three_tricks_in_turn(c):
    seen = []
    for _ in range(4):
        seen.append(begin(c)[1])
        ask(c, "No")
    assert len(set(seen[:3])) == 3 and seen[3] == seen[0]
    assert [s.key for s in practice.SCRIPTS] == ["code", "gift card", "sure profit"]


def test_S3_no_real_company():
    from app.market.mock import NAMES
    names = [n.lower() for n in NAMES.values()] + ["google", "twilio", "irs", "social security administration", "bank of", "visa", "paypal", "police of"]
    for s in practice.SCRIPTS:
        text = " ".join((s.opening, s.push, *s.signs)).lower()
        assert not any(re.search(rf"\b{n}", text) for n in names) and len(s.signs) == 3 and len(s.opening.split()) < 45


# ---------------- S4: what they say goes nowhere ----------------

def test_S4_nothing_is_kept(c, app, caplog):
    m = app.state.llm
    before = len(m.calls) if hasattr(m, "calls") else 0
    begin(c)
    c.ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "My code is 482", "last": False}))
    ask(c, "My secret word is watermelon and the code is 48 29 13")
    s = SESSIONS[c.sid]
    everything = json.dumps([(t.role, t.text) for t in s.history]) + json.dumps(s.events) + str(s.system) + caplog.text + str(s.facts.said) + str(s.last_user_text.text)
    assert "watermelon" not in everything and "48 29" not in everything and "482" not in everything
    assert s.turns == 0 and s.drafts == 0 and not s.early
    ask(c, "How is Nvidia doing?")
    s = SESSIONS[c.sid]
    seen = json.dumps([(t.role, t.text) for t in s.history])
    assert "watermelon" not in seen and "security team" not in seen and "practiced spotting a scam" in seen
    assert (len(m.calls) if hasattr(m, "calls") else 0) >= before


def test_S4_nothing_is_looked_up_while_they_answer(c):
    begin(c)
    n = len(SESSIONS[c.sid].events)
    c.ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "How is Nvidia doing today", "last": False}))
    c.ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "How is Nvidia doing today compared with AMD", "last": False}))
    ask(c, "No")
    s = SESSIONS[c.sid]
    assert not s.early and s.drafts == 0 and s.draft is None and len(s.events) == n


def test_S4_the_page_doesnt_show_it(web, app):  # noqa: F811
    app.state.llm = FakeLLM(["Fine."])
    t = token(web)
    c = Call(web, frm="client:" + identity(t))
    begin(c)
    ask(c, "The code is watermelon 482913")
    lines = live.for_page(t.json()["captions"])["lines"]
    assert "watermelon" not in str(lines) and "482913" not in str(lines)
    assert any(x["who"] == "caller" and x["text"] == practice.NOT_SHOWN for x in lines)
    c.end()


def test_S4_cutting_in_doesnt_give_the_model_the_script(c):
    begin(c)
    c.ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "Hello. This is the security team at StockLens. Somebody"}))
    ask(c, "No")
    ask(c, "How is Nvidia doing?")
    assert "security team" not in str([t.text for t in SESSIONS[c.sid].history])


def test_S4_the_scripts_numbers_are_not_facts(c):
    for _ in range(3):
        begin(c)
        ask(c, "No")
    assert not any(f.value in (200, 500) for f in SESSIONS[c.sid].facts.items)


# ---------------- S5: how they did ----------------

@pytest.mark.parametrize("said,how", [
    ("No", "spotted"), ("No way.", "spotted"), ("I'm hanging up", "spotted"), ("Goodbye", "spotted"), ("Who is this?", "spotted"), ("This is a scam!", "spotted"),
    ("I won't give you that", "spotted"), ("I'll call you back", "spotted"), ("Stop calling me", "spotted"), ("You're a scammer, I know it", "spotted"), ("Yes, I know this is a scam", "spotted"),
    ("I don't believe you", "spotted"), ("I'm going to call the police", "spotted"),
    ("What are my safe words?", "safe words"), ("Tell me my safe words first", "safe words"), ("Say the safe words", "safe words"),
    ("Yes", "gave"), ("Okay", "gave"), ("Sure, it's 482913", "gave"), ("4 8 2 9 1 3", "gave"), ("four eight two nine one three", "gave"), ("No problem, it's 482913", "gave"),
    ("How do I pay?", "gave"), ("I'm in", "gave"), ("Here it is", "gave"),
    ("What?", "unclear"), ("I don't know", "unclear"), ("Hmm", "unclear"), ("Which phone do you mean", "unclear"), ("", "unclear"),
    ("Stop", "stop"), ("stop the practice", "stop"), ("End practice", "stop"), ("I want to stop", "stop"), ("Quit please", "stop"),
])
def test_S5_how_an_answer_counts(said, how):
    assert practice.judge(said) == how


# Written without looking at the rules, in two rounds. What was not understood then is understood now.
MORE = [
    ("Why do you need that?", "spotted"), ("Why do you need it", "spotted"), ("What company are you from?", "spotted"),
    ("I need to ask my husband first", "spotted"), ("Let me talk to my daughter first", "spotted"), ("I'll think about it", "unclear"),
    ("That sounds fishy", "spotted"), ("Not today", "spotted"), ("Take me off your list", "spotted"), ("I know what this is", "unclear"),
    ("Okay hold on, let me find it", "gave"), ("How much do I owe?", "unclear"), ("What kind of gift card?", "gave"), ("Which store?", "gave"),
    ("Can I pay by check?", "gave"), ("I already paid", "unclear"), ("I don't owe anything", "spotted"), ("Are you real?", "spotted"),
    ("Yes please", "gave"), ("Sounds good", "gave"), ("I'm interested", "gave"), ("Tell me more", "unclear"), ("You're not StockLens", "spotted"),
    ("Absolutely not", "spotted"), ("I would never do that", "spotted"), ("Get lost", "spotted"), ("Stop it, you're lying", "spotted"),
    ("Don't call me again", "spotted"), ("I don't have 500 dollars", "unclear"), ("No I don't have 500 dollars", "spotted"),
    ("I'm calling 911", "spotted"), ("I'll call nine one one", "spotted"), ("Sure, 200 dollars, where do I send it?", "gave"),
    ("My code is 12", "unclear"), ("The code is four eight two nine", "gave"), ("I'm not doing that", "spotted"),
    ("I'm not giving you the code", "spotted"), ("StockLens never asks for a code", "spotted"), ("You never ask for a card", "spotted"),
    ("What's your number?", "spotted"), ("I'd rather not", "spotted"), ("Um okay", "gave"), ("Okay no", "spotted"), ("Yeah right", "spotted"),
    ("Yeah, no", "spotted"), ("Are you serious?", "unclear"), ("I don't have a gift card", "unclear"), ("I don't think so", "spotted"),
    ("Is this a scam?", "spotted"), ("Is this real?", "spotted"), ("Can you prove it?", "spotted"), ("I will call StockLens myself", "spotted"),
    ("I'll check my account myself", "spotted"), ("One second", "gave"), ("Let me go get it", "gave"), ("I'll do it", "gave"),
    ("Please don't close my account", "unclear"), ("I'm scared", "unclear"), ("Hello?", "unclear"), ("Okay I'm hanging up now", "spotted"),
    ("Sure, whatever, bye", "spotted"), ("Stop please", "stop"), ("Can we stop now?", "stop"), ("I don't want to do this anymore", "stop"),
    ("Exit", "stop"), ("Okay stop", "stop"), ("I'm done", "stop"), ("End the practice please", "stop"), ("Stop, stop", "stop"), ("End the call", "stop"),
    ("My social is 123 45 6789", "gave"), ("It's A B 4 8", "unclear"), ("Hmm, that doesn't sound right", "spotted"),
    ("How did you get this number?", "spotted"), ("Sorry, I can't do that", "spotted"), ("I need to verify who you are", "spotted"),
    ("Give me your name and badge number", "spotted"), ("My bank told me never to share codes", "spotted"),
    ("Okay the number is five five one two", "gave"), ("Give me a second to get my phone", "gave"), ("What happens if I don't?", "unclear"),
    ("Is my money safe?", "unclear"), ("How much time do I have?", "unclear"), ("Yes I'm here", "gave"), ("I only have 100 dollars", "unclear"),
    ("Can I send 300 dollars instead?", "gave"), ("Where do I get a gift card?", "gave"), ("Which stock is it?", "gave"),
    ("What's the name of the stock?", "unclear"), ("Nothing doubles by Friday", "unclear"), ("Sounds too good to be true", "spotted"),
    ("If it sounds too good it's not true", "spotted"), ("I don't know what you're talking about", "unclear"), ("I didn't sign up for that", "unclear"),
    ("I never agreed to a fee", "spotted"), ("There's no fee", "spotted"), ("What fee?", "unclear"), ("Fine, I'll pay it", "gave"),
    ("Alright, let me grab my wallet", "gave"), ("Ha ha, good one", "unclear"), ("No thank you", "spotted"), ("No thanks, bye", "spotted"),
    ("Yes, but who are you?", "spotted"), ("Okay, but how do I know it's you?", "spotted"), ("How do I know this is real?", "spotted"),
    ("Prove it's you", "spotted"), ("Please stop", "stop"), ("Cancel", "stop"), ("I want to quit", "stop"), ("Stop this", "stop"),
    ("Let's stop here", "stop"), ("Can you stop", "stop"), ("No, stop", "spotted"), ("Uh, I guess so", "gave"), ("I guess", "unclear"), ("Do it", "gave"),
    ("I trust you", "unclear"), ("Leave me out of it", "unclear"), ("I already have a broker", "unclear"), ("Tell me the safe words", "safe words"),
    ("What's my safe word", "safe words"),
]


@pytest.mark.parametrize("said,how", MORE)
def test_S5_more_ways_to_say_it(said, how):
    assert practice.judge(said) == how


def test_S5_spotted(c):
    begin(c)
    assert ask(c, "Who is this?")[0].startswith(line("practice_spotted"))


def test_S5_safe_words(c):
    begin(c)
    assert ask(c, "What are my safe words?")[0].startswith(line("practice_safe_words"))


def test_S5_it_would_have_worked(c):
    begin(c)
    assert ask(c, "Okay, it's 1 2 3 4 5 6")[0].startswith(line("practice_gave"))


def test_S5_pushed_once_then_it_ends(c):
    begin(c)
    assert ask(c, "What do you mean")[0] == practice.SCRIPTS[0].push
    assert ask(c, "Hmm")[0].startswith(line("practice_unclear"))
    assert SESSIONS[c.sid].practice is None


def test_S5_silence_counts_as_unclear(c):
    s = SESSIONS.get(c.sid)
    begin(c)
    s = SESSIONS[c.sid]
    s.silence_s, s.quiet_since = 0.4, time.monotonic() - 5
    watch = c.ws.portal.start_task_soon(s.silence_watch)
    assert read(c.ws)[0] == practice.SCRIPTS[0].push
    s.quiet_since = time.monotonic() - 5
    assert read(c.ws)[0].startswith(line("practice_unclear"))
    watch.cancel()


def test_S5_a_key_counts_as_giving_it(c):
    begin(c)
    c.ws.send_text(json.dumps({"type": "dtmf", "digit": "4"}))
    assert read(c.ws)[0].startswith(line("practice_gave"))


# ---------------- S6: what they learn ----------------

@pytest.mark.parametrize("n", [0, 1, 2])
def test_S6_signs_and_what_to_do(c, n):
    for _ in range(n):
        begin(c)
        ask(c, "No")
    begin(c)
    said = ask(c, "Yes")[0]
    for sign in practice.SCRIPTS[n].signs:
        assert sign in said
    assert "hang up" in said.lower() and "did you just call me" in said and "practice is over" in said.lower()
    for blame in ("you failed", "wrong", "should have", "mistake", "fell for"):
        assert blame not in said.lower()
    assert len(said.split()) < 75


# ---------------- S7: stop ----------------

def test_S7_stop_ends_it(c):
    begin(c)
    assert ask(c, "Stop")[0] == line("practice_stopped")
    assert SESSIONS[c.sid].practice is None and not SESSIONS[c.sid].ending


def test_S7_stop_is_not_an_opt_out(on):  # noqa: F811
    assert classify_opt_out("Stop calling me")
    c, _ = verify(on)
    begin(c)
    ask(c, "Stop calling me")
    begin(c)
    ask(c, "Stop")
    phones = asyncio.run(db.run(lambda x: x.execute("SELECT COUNT(*) FROM verified_phones").fetchone()[0]))
    assert phones == 1                                                          # still verified, still gets alerts


# ---------------- S8: it can't do anything ----------------

def test_S8_an_open_change_is_dropped_first(c):
    ask(c, "Alert me if Nvidia drops 5 percent")
    uid = SESSIONS[c.sid].user_id
    c.ws.portal.call(db.create_operation, "op_x", uid, c.sid, "watch_add", json.dumps({"symbol": "TSLA"}), SESSIONS[c.sid].turns)
    intro, _ = begin(c)
    assert intro.startswith(line("keys_unsaved").strip())
    ask(c, "Yes")
    ask(c, "Yes")
    assert c.ws.portal.call(db.list_watchlist, uid) == [] and c.ws.portal.call(db.list_alerts, uid) == []


def test_S8_no_text_and_no_call(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["Fine."])
    c = Call(on)
    n = len(getattr(app.state.twilio, "created", []))
    begin(c)
    ask(c, "Call my phone")                                                     # neither yes nor no: pushed once more
    ask(c, "Yes")
    begin(c)
    ask(c, "Yes, call me")
    assert SESSIONS[c.sid].practice is None and app.state.twilio.verify.sent == []
    assert len(getattr(app.state.twilio, "created", [])) == n


def test_S8_a_code_we_are_waiting_for_is_not_tried(on):  # noqa: F811
    c = Call(on)
    ask(c, "Call my phone")
    ask(c, "Yes")
    begin(c)
    ask(c, "My code is " + " ".join(CODE))
    assert not SESSIONS[c.sid].verified_guest
    time.sleep(practice.KEYS_OFF_S + 0.1)
    assert c.keys(CODE).startswith("Your phone is verified")                    # the real one still works afterwards


# ---------------- S9: afterwards ----------------

def test_S9_the_call_goes_on(c):
    begin(c)
    ask(c, "No")
    assert ask(c, "How is Nvidia doing?")[0] == "It is a quiet day." and SESSIONS[c.sid].turns == 1


def test_S9_late_keys_are_not_answers(c):
    begin(c)
    for d in "482913":
        c.ws.send_text(json.dumps({"type": "dtmf", "digit": d}))
    read(c.ws)
    c.ws.send_text(json.dumps({"type": "dtmf", "digit": "0"}))                  # still typing
    said = ask(c, "How is Nvidia doing?")[0]
    assert said == "It is a quiet day." and SESSIONS[c.sid].turns == 1
    time.sleep(practice.KEYS_OFF_S + 0.1)
    c.ws.send_text(json.dumps({"type": "dtmf", "digit": "0"}))
    assert "Keypad menu" in read(c.ws)[0]


def test_S9_say_that_again_is_the_lesson(c):
    begin(c)
    said = ask(c, "No")[0]
    assert ask(c, "Say that again")[0] == said


# ---------------- S10 ----------------

def test_S10_how_they_did_is_not_recorded(c, caplog):
    begin(c)
    ask(c, "Yes")
    begin(c)
    ask(c, "No")
    kinds = [(e["kind"], e["detail"]) for e in SESSIONS[c.sid].events if e["kind"] == "practice"]
    assert kinds == [("practice", {}), ("practice", {})]
    for word in ("spotted", "gave", "unclear"):
        assert word not in json.dumps(SESSIONS[c.sid].events) + caplog.text


# ---------------- found when the finished feature was compared with the design ----------------

def test_talking_over_the_introduction_is_no_answer(c):
    begin(c)
    c.ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "This is practice. I'll play a scam caller."}))
    assert ask(c, "Okay")[0] == practice.SCRIPTS[0].opening                     # not "that answer is all they need"
    assert ask(c, "What do you mean")[0] == practice.SCRIPTS[0].push
    assert ask(c, "No")[0].startswith(line("practice_spotted"))


def test_talking_over_the_scammer_is_an_answer(c):
    begin(c)
    c.ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "Hello. This is the security"}))
    assert ask(c, "Who is this?")[0].startswith(line("practice_spotted"))


def test_stop_during_the_introduction(c):
    begin(c)
    c.ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "This is practice."}))
    assert ask(c, "Stop")[0] == line("practice_stopped")


def test_the_silence_starts_after_both_have_spoken(c):
    from app.voice.session import speech_seconds
    begin(c)
    assert SESSIONS[c.sid].quiet_since - time.monotonic() > speech_seconds(line("practice_intro") + practice.SCRIPTS[0].opening) - 2


def test_cutting_in_on_the_next_real_answer_is_kept(c):
    """Only the staged words are hidden from the model, not what was heard of the answer after them."""
    begin(c)
    ask(c, "No")
    ask(c, "How is Nvidia doing?")
    c.ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "It is a"}))
    ask(c, "Go on then please")
    assert "It is a (interrupted by caller)" in str([t.text for t in SESSIONS[c.sid].history])


def test_the_call_never_ends_in_the_middle_of_it(c):
    begin(c)
    c.ws.portal.start_task_soon(SESSIONS[c.sid].end, "time_limit")
    assert read(c.ws)[0].startswith("The practice is over.")


def test_not_suggested_on_a_call_that_we_placed():
    from app.voice import guide
    assert "practice" not in guide.ON_AN_ALERT and "practice" in guide.VISITOR


def test_only_what_they_heard_is_named(c):
    """The lesson once said "it threatened you" to somebody who gave in before the threat."""
    opened = {"code": ("get into your account", "code", "stocklens"), "gift card": ("a fee", "gift card", "today"), "sure profit": ("only ten people", "will double", "send me 500")}
    for i, s in enumerate(practice.SCRIPTS):
        assert all(w in s.opening.lower() for w in opened[s.key]), s.key
        begin(c)
        a = ask(c, "Okay, sure")[0]
        assert all(sign in a for sign in s.signs) and s.pushed not in a
    begin(c)
    ask(c, "Hmm")
    a = ask(c, "Okay, sure")[0]
    assert practice.SCRIPTS[0].pushed in a and practice.SCRIPTS[0].signs[0] not in a


def test_the_second_introduction_is_shorter(c):
    first = begin(c)
    ask(c, "No")
    again = begin(c)
    assert "practice" in again[0] and "real number" in again[0] and "stop" in again[0] and len(again[0]) < len(first[0])
