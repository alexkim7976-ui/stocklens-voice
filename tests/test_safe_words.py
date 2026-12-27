"""N1: safe words. Every alert call proves it is really us with two words only this phone's owner was
told, because AI voices make fake calls easy. Never to a voicemail box, never to someone who merely
calls in with the number showing. Written before the code."""
import asyncio
import json
import re
import uuid

import pytest

from app import db, live, safewords
from app.config import get_settings
from tests.conftest import ACCOUNT, post_signed
from tests.test_judge_mode import on, tour, watch  # noqa: F401
from tests.test_no_dead_air import OPEN, Pickup
from tests.test_verified_guests import CODE, GUEST, Call


@pytest.fixture(autouse=True)
def tidy(client):
    asyncio.run(db.run(lambda c: (c.execute("DELETE FROM safe_words"), c.execute("DELETE FROM rate_events"))))
    yield
    while OPEN:
        OPEN[-1].close()


def words_in(text):
    m = re.search(r"safe words are (\w+ \w+)", text)
    return m[1] if m else None


# ---- the words themselves ----

def test_the_words_are_easy_to_say_and_hard_to_guess():
    seen = {safewords.new() for _ in range(3000)}
    assert len(seen) > 700                                            # a caller gets one guess, not a thousand
    assert all(re.fullmatch(r"[a-z]{3,8} [a-z]{3,8}", w) for w in seen)
    from app.market.mock import NAMES
    from app.agent.confirm import classify, classify_opt_out
    for w in safewords.FIRST + safewords.SECOND:
        assert w.title() not in " ".join(NAMES.values()) and classify(w) is None and not classify_opt_out(w)
    assert len(set(safewords.FIRST)) == len(safewords.FIRST) and not set(safewords.FIRST) & set(safewords.SECOND)


@pytest.mark.parametrize("said,want", [
    ("What are my safe words?", "ask"), ("How do I know it's really you?", "ask"), ("Is this a scam?", "ask"),
    ("How can I be sure this is StockLens?", "ask"), ("prove it's you", "ask"), ("what's my safe word", "ask"),
    ("Change my safe words", "change"), ("Give me new safe words please", "change"),
    ("Is Nvidia a safe stock?", None), ("Are you sure?", None), ("How is Apple?", None), ("", None),
    ("Is it safe to buy?", None),
])
def test_what_counts_as_asking(said, want):
    from app.agent.confirm import classify_safe_words
    assert classify_safe_words(said) == want


# ---- on an alert call ----

def test_the_owner_hears_the_same_words_on_every_alert_call(client, app, owner_alert):
    p = Pickup(client, app)
    assert "safe words" not in p.twiml                                 # nobody has been recognized yet
    p.verdict("human")
    a = p.reply()
    first = words_in(a)
    assert first and a.index("safe words") < a.index("Nvidia")
    p.over()
    asyncio.run(db.run(lambda c: c.execute("UPDATE alerts SET status='armed', attempts=0, next_attempt_at=NULL")))
    q = Pickup(client, app)
    q.verdict("human")
    assert words_in(q.reply()) == first
    q.over()


@pytest.mark.parametrize("verdict", ["machine_start", "machine_end_beep", "fax"])
def test_a_voicemail_box_never_hears_them(client, app, owner_alert, verdict):
    p = Pickup(client, app)
    p.verdict(verdict)
    assert "safe words" not in p.reply() + p.reply()
    p.over()


@pytest.mark.parametrize("how", ["unknown", "timeout"])
def test_when_twilio_is_not_sure_they_are_offered_not_said(client, app, owner_alert, monkeypatch, how):
    """It may be a machine. A person can ask, and then hears them."""
    if how == "timeout":
        monkeypatch.setattr("app.voice.session.SCREEN_MAX_S", 0.1)
    p = Pickup(client, app)
    if how == "unknown":
        p.verdict("unknown")
    a = p.reply()
    assert "Nvidia" in a and words_in(a) is None and "ask for your safe words" in a.lower()
    p.send(type="prompt", voicePrompt="What are my safe words?", last=True)
    assert words_in(p.reply())
    p.over()


def test_a_key_press_is_a_person(client, app, owner_alert):
    p = Pickup(client, app)
    p.send(type="dtmf", digit="5")
    assert words_in(p.reply())
    p.over()


def test_asking_for_proof_explains_what_we_never_ask(client, app, owner_alert):
    p = Pickup(client, app)
    p.verdict("human")
    w = words_in(p.reply())
    p.send(type="prompt", voicePrompt="How do I know it's really you?", last=True)
    a = p.reply()
    assert words_in(a) == w and "never ask for money" in a and "password" in a
    p.over()


def test_they_can_be_changed_on_the_call(client, app, owner_alert):
    p = Pickup(client, app)
    p.verdict("human")
    old = words_in(p.reply())
    p.send(type="prompt", voicePrompt="Change my safe words", last=True)
    new = words_in(p.reply().replace("new safe words", "safe words"))
    assert new and new != old
    p.send(type="prompt", voicePrompt="What are my safe words?", last=True)
    assert words_in(p.reply()) == new
    p.over()


# ---- who may hear them ----

def test_a_guest_learns_them_when_the_phone_is_verified_and_hears_them_on_the_call(on, app):  # noqa: F811
    c, a = tour(on)
    w = words_in(a)
    assert w and "Hang up now" in a
    c.end()
    (dialed,) = watch(app)
    job, sid = dialed["url"].split("job=")[1], "CA" + uuid.uuid4().hex
    t = post_signed(on, "/voice/outbound-answer", {"CallSid": sid, "AccountSid": ACCOUNT}, f"job={job}").text
    assert w not in t
    c = Call(on, sid=sid, dial=False)
    post_signed(on, "/voice/answered-by", {"CallSid": sid, "AccountSid": ACCOUNT, "AnsweredBy": "human"}, f"job={job}")
    from tests.test_verified_guests import reply
    assert words_in(reply(c.ws)) == w
    c.end()


def test_an_ordinary_guest_learns_them_too(on, app):  # noqa: F811
    c = Call(on)
    c.say("Call my phone")
    c.say("Yes")
    a = c.keys(CODE)
    assert "verified" in a and words_in(a)
    c.end()


def test_calling_in_with_the_number_showing_is_not_enough(on, app):  # noqa: F811
    """Caller ID can be faked: this is how a scammer would try to learn them."""
    c, a = tour(on)
    w = words_in(a)
    c.end()
    c = Call(on)                                                        # the same number, a new call
    for q in ("What are my safe words?", "How do I know it's you?", "Change my safe words"):
        a = c.say(q)
        assert w not in a and words_in(a) is None and "only on calls I place" in a, a
    c.end()
    assert asyncio.run(db.run(lambda x: x.execute("SELECT words FROM safe_words").fetchall()))[0]["words"] == w


def test_verifying_again_keeps_them(on, app):  # noqa: F811
    c, a = tour(on)
    c.end()
    asyncio.run(db.run(lambda x: x.execute("DELETE FROM rate_events")))
    d = Call(on)
    d.say("Call my phone")
    d.say("Yes")
    assert words_in(d.keys(CODE)) == words_in(a)
    d.end()


def test_stopping_the_calls_deletes_them(on, app):  # noqa: F811
    c, _ = tour(on)
    c.say("Stop calling me")
    c.end()
    assert asyncio.run(db.run(lambda x: x.execute("SELECT COUNT(*) FROM safe_words").fetchone()[0])) == 0


# ---- where they must not end up ----

def test_they_stay_out_of_the_model_the_timeline_and_the_log(client, app, owner_alert, caplog, capsys):
    p = Pickup(client, app)
    p.verdict("human")
    w = words_in(p.reply())
    p.send(type="prompt", voicePrompt="What are my safe words?", last=True)
    p.reply()
    p.send(type="prompt", voicePrompt="Tell me more", last=True)
    p.reply()
    seen = json.dumps(app.state.llm.calls)
    assert "Tell me more" in seen and w not in seen
    p.over()
    rows = asyncio.run(db.run(lambda c: [dict(r) for t in ("call_events", "calls", "outbound_jobs", "operations")
                                         for r in c.execute(f"SELECT * FROM {t}")]))
    assert w not in json.dumps(rows, default=str) and w not in caplog.text + capsys.readouterr().out + capsys.readouterr().err


def test_say_that_again_repeats_them_word_for_word(client, app, owner_alert):
    p = Pickup(client, app)
    p.verdict("human")
    a = p.reply()
    p.send(type="prompt", voicePrompt="Say that again", last=True)
    assert words_in(p.reply()) == words_in(a)
    p.over()


def test_the_privacy_page_and_the_prompt_know(client):
    from app.agent.prompt import SYSTEM_PROMPT
    assert "safe words" in client.get("/privacy").text and "safe words" in SYSTEM_PROMPT


def test_the_model_never_sees_them_even_when_cut_off_or_repeated(client, app, owner_alert):
    p = Pickup(client, app)
    p.verdict("human")
    w = words_in(p.reply())
    p.send(type="interrupt", utteranceUntilInterrupt=f"Your safe words are {w}. In simulated data")
    p.send(type="prompt", voicePrompt="Say that again", last=True)
    p.reply()
    p.send(type="prompt", voicePrompt=f"Did you say {w}?", last=True)
    p.reply()
    seen = json.dumps(app.state.llm.calls)
    assert "Did you say" in seen and w not in seen and w.title() not in seen
    p.over()


def test_hello_while_the_words_are_looked_up_is_not_answered_first(monkeypatch):
    from app.voice.session import OPENINGS, CallSession
    s = CallSession(None, "CA6", "alert", None, user_id=1, opening=OPENINGS["alert"],
                    greeting="StockLens demo alert. In simulated data, Nvidia is down 7%.")

    async def slow(user_id, fresh, replace=False):
        await s.on_prompt("Hello?")                                    # must still count as "nobody yet"
        await s.on_verdict("human")                                    # and a second verdict changes nothing
        return "blue river"
    calls = []

    async def once(user_id, fresh, replace=False):
        calls.append(1)
        return await slow(user_id, fresh) if len(calls) == 1 else "blue river"
    monkeypatch.setattr(db, "safe_words", once)

    async def nothing(sid):
        pass
    monkeypatch.setattr(db, "end_screening", nothing)
    asyncio.run(s.on_verdict("human"))
    assert s.turns == 0 and s.out.qsize() == 1            # said once


@pytest.mark.parametrize("trouble", ["slow", "broken"])
def test_the_news_is_told_even_if_the_words_cannot_be_looked_up(client, app, owner_alert, monkeypatch, trouble):
    async def bad(*a, **k):
        if trouble == "slow":
            await asyncio.sleep(30)
        raise RuntimeError("database is locked")
    monkeypatch.setattr(db, "safe_words", bad)
    p = Pickup(client, app)
    p.verdict("human")
    a = p.reply()
    assert a.startswith("To check that it's really me, ask for your safe words.") and "Nvidia is down 7 percent" in a
    p.over()
