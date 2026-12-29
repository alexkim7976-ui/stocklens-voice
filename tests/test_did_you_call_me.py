"""\"Did you just call me?" Somebody got a call from "StockLens" and calls the number they know, to check. The true answer only
where the caller ID can't be faked; for everybody else the same words, whether we called or not. Written before the code."""
import asyncio
import json
import time

import pytest

from app import db
from app.agent.confirm import classify_called_me, classify_catch_up, classify_safe_words
from app.agent.i18n import line
from app.config import get_settings
from app.privacy import PhoneNumber
from app.voice.outbound import OutboundError, place_call
from app.voice.session import SESSIONS
from tests.test_judge_mode import on  # noqa: F401
from tests.test_no_dead_air import OPEN, Pickup
from tests.test_slower import ask
from tests.test_verified_guests import CODE, GUEST, OWNER, Call, verify

PROVEN = {"StirVerstat": "TN-Validation-Passed-A"}
UNKNOWN = "I can't tell you that on this call"


@pytest.fixture(autouse=True)
def tidy(client):
    yield
    while OPEN:
        OPEN[-1].close()


def rang(phone, seconds_ago=300):
    key = PhoneNumber(phone).rate_key("placed")
    asyncio.run(db.run(lambda c: c.execute("INSERT INTO rate_events (key, created_at) VALUES (?, ?)", (key, time.time() - seconds_ago))))


@pytest.mark.parametrize("said", [
    "Did you just call me?", "Did you call me?", "did you call me a minute ago", "Hi, did you just call me?", "Did StockLens call me today?",
    "Was that you who called me?", "Was that really you?", "Was that you?", "I just got a call from you", "I got a call from this number",
    "I missed a call from you", "Did I miss a call from you?", "Is this the number that called me?", "Why did you call me?", "Who called me?",
    "I got a call from someone claiming to be StockLens, was that you?", "Somebody called me saying they were StockLens", "Did this number call me earlier?",
    "Was the call I got real?", "Was that call from you?", "Did you call my phone just now?", "I got a call, was it a scam?",
])
def test_what_counts(said):
    assert classify_called_me(said)


@pytest.mark.parametrize("said", [
    "Call me", "Call my phone", "Can you call me?", "Call me again if it drops another 2 percent", "Call me back in ten minutes", "Don't call me",
    "How is Nvidia?", "Did Nvidia fall?", "Was that a big move?", "What did I miss?", "What are my safe words?", "Is this a scam?", "", "Will you call me?",
    "Did my alert go off?", "What do you call that?", "Did you say Tesla?", "Why did it move?", "When will you call me?", "Yes", "Was that Nvidia?",
])
def test_what_does_not(said):
    assert not classify_called_me(said)


def test_the_neighbours_keep_their_meaning():
    assert classify_catch_up("What did I miss?") and classify_safe_words("Is this a scam?") == "ask" and classify_safe_words("How do I know it's you?") == "ask"


# ---------------- a number that can't be faked ----------------

def test_yes_and_when(on):  # noqa: F811
    rang(GUEST, 5 * 60 + 5)
    c = Call(on, **PROVEN)
    said = ask(c, "Did you just call me?")[0]
    assert said.startswith("Yes, I called this phone about 5 minutes ago") and "it wasn't me" in said and "safe words" in said
    assert "Nvidia" not in said and "alert" not in said.lower()              # what it was about is nobody's business


@pytest.mark.parametrize("ago,words", [(20, "about a minute ago"), (100, "about 2 minutes ago"), (54 * 60, "about 54 minutes ago"), (3700, "about an hour ago"),
                                       (5 * 3600, "about 5 hours ago")])
def test_how_long_ago(on, ago, words):  # noqa: F811
    rang(GUEST, ago)
    assert words in ask(Call(on, **PROVEN), "Did you call me?")[0]


def test_the_newest_one_counts(on):  # noqa: F811
    rang(GUEST, 7200)
    rang(GUEST, 600)
    assert "about 10 minutes ago" in ask(Call(on, **PROVEN), "Did you call me?")[0]


def test_no(on):  # noqa: F811
    rang("+12125550199", 60)                                                    # somebody else's
    said = ask(Call(on, **PROVEN), "Did you just call me?")[0]
    assert said.startswith("No, I haven't called this phone in the last 24 hours") and "never ask for money" in said


def test_yesterday_is_no(on):  # noqa: F811
    rang(GUEST, 25 * 3600)
    assert ask(Call(on, **PROVEN), "Did you call me?")[0].startswith("No, ")


# ---------------- everybody else ----------------

@pytest.mark.parametrize("form", [{}, {"StirVerstat": "TN-Validation-Passed-B"}, {"StirVerstat": "TN-Validation-Failed-A"}, {"StirVerstat": "No-TN-Validation"}])
def test_a_number_that_may_be_faked_learns_nothing(on, form):  # noqa: F811
    without = ask(Call(on, **form), "Did you just call me?")[0]
    rang(GUEST, 60)
    asked = Call(on, **form)
    assert ask(asked, "Did you just call me?")[0] == without and without.startswith(UNKNOWN)
    assert "minute" not in without and "safe words" in without
    kinds = [(e["kind"], e["detail"]) for e in SESSIONS[asked.sid].events]
    assert ("called_me", {"told": False}) in kinds                              # and the log doesn't know more either


@pytest.mark.parametrize("frm", ["+266696687", "anonymous", ""])
def test_a_hidden_number(on, frm):  # noqa: F811
    assert ask(Call(on, frm=frm, **PROVEN), "Did you call me?")[0].startswith(UNKNOWN)


def test_a_browser(on):  # noqa: F811
    assert ask(Call(on, frm="client:web-abc", **PROVEN), "Did you call me?")[0].startswith(UNKNOWN)


def test_the_code_or_the_pin_is_proof_too(on, monkeypatch):  # noqa: F811
    rang(GUEST, 600)
    c, _ = verify(on)
    assert "about 10 minutes ago" in ask(c, "Did you call me earlier?")[0]
    monkeypatch.setattr(get_settings(), "owner_pin", "4821")
    rang(OWNER, 1200)
    o = Call(on, frm=OWNER)
    assert ask(o, "Did you call me?")[0].startswith(UNKNOWN)                     # not yet
    p = Call(on, frm=OWNER)
    assert "PIN accepted" in p.keys("4821")
    assert "about 20 minutes ago" in ask(p, "Did you call me?")[0]


# ---------------- on a call that we placed ----------------

def test_on_our_own_call(client, app, owner_alert):
    p = Pickup(client, app)
    p.verdict("human")
    p.reply()
    p.send(type="prompt", voicePrompt="Was that you who called me?", last=True)
    said = p.reply()
    assert said.startswith("Yes, I placed this call") and "what are my safe words" in said


# ---------------- what is kept ----------------

def test_every_call_we_place_is_noted_as_a_time_and_a_code(client, app, owner_alert):
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM rate_events")))
    Pickup(client, app, connect=False)
    rows = asyncio.run(db.run(lambda c: [tuple(r) for r in c.execute("SELECT key FROM rate_events")]))
    assert (PhoneNumber(OWNER).rate_key("placed"),) in rows and OWNER[1:] not in str(rows)


def test_a_call_that_twilio_refused_never_happened(client, app):
    from twilio.base.exceptions import TwilioRestException
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM rate_events")))

    class No:
        class calls:
            @staticmethod
            def create(**kw):
                raise TwilioRestException(400, "x")
    with pytest.raises(OutboundError):
        asyncio.run(place_call(No, OWNER, "outbound_test"))
    assert asyncio.run(db.last_placed(PhoneNumber(OWNER).rate_key("placed"), 86_400)) is None


def test_gone_after_two_days(client):
    rang(GUEST, 3 * 86_400)
    asyncio.run(db.purge_old(time.time(), 30))
    key = PhoneNumber(GUEST).rate_key("placed")
    assert asyncio.run(db.run(lambda c: c.execute("SELECT COUNT(*) FROM rate_events WHERE key=?", (key,)).fetchone()[0])) == 0


def test_the_model_is_not_asked(on, app):  # noqa: F811
    c = Call(on, **PROVEN)
    before = SESSIONS.get(c.sid)
    said = ask(c, "Did you just call me?")[0]
    assert said and SESSIONS[c.sid].turns == 0
    c.ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "Did you just call", "last": False}))     # no early answer either
    assert SESSIONS[c.sid].drafts == 0


def test_an_open_question_is_closed_first(on):  # noqa: F811
    c = Call(on, **PROVEN)
    ask(c, "Alert me if Nvidia drops 5 percent")
    assert ask(c, "Did you call me?")[0].startswith(line("keys_unsaved").strip())
    ask(c, "Yes")
    assert c.ws.portal.call(db.list_alerts, SESSIONS[c.sid].user_id) == []


def test_the_code_is_still_expected(on, app):  # noqa: F811
    c = Call(on)
    ask(c, "Call my phone")
    ask(c, "Yes")
    ask(c, "Did you just call me?")
    assert c.keys(CODE).startswith("Your phone is verified")
