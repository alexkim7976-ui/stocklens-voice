"""L1: captions on the browser call page. Each visitor sees only their own call, nothing is stored,
and the owner's dashboard still never shows a guest's words. Written first."""
import asyncio
import json

import pytest

from app import db, live
from app.config import get_settings
from tests.conftest import ACCOUNT, FakeLLM, post_signed
from tests.test_live_captions import now_live
from tests.test_verified_guests import OPEN, Call
from tests.test_web_call import token, web  # noqa: F401


@pytest.fixture(autouse=True)
def tidy(client):
    yield
    for c in list(OPEN):
        c.end()


def identity(r):
    import jwt
    return jwt.decode(r.json()["token"], options={"verify_signature": False})["grants"]["identity"]


def read(client, key):
    r = client.get("/call/captions", headers={"X-Captions-Key": key} if key is not None else {})
    assert r.headers["cache-control"] == "no-store"
    return r


def test_a_visitor_sees_their_own_call(web, app):  # noqa: F811
    app.state.llm = FakeLLM(["Nvidia is ", "up 1.2% today."])
    t = token(web)
    key = t.json()["captions"]
    assert read(web, key).json() == {"live": False, "lines": []}
    c = Call(web, frm="client:" + identity(t))
    c.say("How is Nvidia?")
    d = read(web, key).json()
    assert d["live"] is True and d["lines"][0]["who"] == "agent"                 # the greeting
    assert [(x["who"], x["text"].strip()) for x in d["lines"] if x["who"] != "tech"][-2:] == \
        [("caller", "How is Nvidia?"), ("agent", "Nvidia is up 1.2 percent today.")]
    c.ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "Nvidia is"}))
    c.say("Wait")
    assert any(x["cut"] for x in read(web, key).json()["lines"])
    c.end()
    assert read(web, key).json() == {"live": False, "lines": []} and not live.CALLS


def test_nobody_else_can_read_it(web, app):  # noqa: F811
    app.state.llm = FakeLLM(["secret answer"])
    mine, other = token(web, "203.0.113.5"), token(web, "203.0.113.6")
    assert mine.json()["captions"] != other.json()["captions"]
    c = Call(web, frm="client:" + identity(mine))
    c.say("My private question")
    for key in (other.json()["captions"], identity(mine), "", None, "x" * 5000, "*", "%"):
        r = read(web, key)
        assert r.json() == {"live": False, "lines": []}, key
    assert "private" not in json.dumps(now_live(web))                            # nor the owner's dashboard
    assert now_live(web) == []
    c.end()


def test_phone_calls_are_never_captioned(web, app):  # noqa: F811
    app.state.llm = FakeLLM(["hi"])
    c = Call(web)
    c.say("How is Nvidia?")
    assert live.CALLS == {}
    c.end()


def test_codes_never_show_up(web, app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "judge_code", "730146")
    t = token(web)
    c = Call(web, frm="client:" + identity(t))
    c.say("Judge demo")
    c.say("7 3 0 1 4 6")
    text = json.dumps(read(web, t.json()["captions"]).json())
    assert "judge code" in text and "7 3 0" not in text and "730146" not in text
    c.end()


def test_nothing_is_stored(web, app):  # noqa: F811
    app.state.llm = FakeLLM(["hi"])
    t = token(web)
    c = Call(web, frm="client:" + identity(t))
    c.say("A very unusual sentence")
    c.end()

    def everything(x):
        names = [r["name"] for r in x.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return json.dumps([[list(r) for r in x.execute(f"SELECT * FROM {n}")] for n in names], default=str)
    db_text = asyncio.run(db.run(everything))
    assert "unusual sentence" not in db_text and t.json()["captions"] not in db_text and identity(t) not in db_text


def test_a_forged_page_field_cannot_join_someone_elses_captions(web, app):  # noqa: F811
    """The identity comes from Twilio's signed From, not from what the socket or page says."""
    t = token(web)
    sid = "CAwebforge" + "0" * 22
    post_signed(web, "/voice/incoming", {"CallSid": sid, "AccountSid": ACCOUNT, "From": "client:web-other"})
    c = Call(web, sid=sid, dial=False, frm="client:" + identity(t))
    c.say("hello")
    assert read(web, t.json()["captions"]).json()["lines"] == []
    c.end()


def test_the_page_shows_captions_and_a_whole_keypad(web):  # noqa: F811
    page = web.get("/call").text
    assert 'role="log"' in page and "/call/captions" in page and "innerHTML" not in page
    for k in "1234567890*#":
        assert f'data-k="{k}"' in page, k
