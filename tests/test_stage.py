"""Q4: one screen to film beside the phone: large captions, and the path of each turn lighting up, from the phone
to Twilio, the server and the model and back. The owner's own calls only, and nothing on it that shouldn't be in a
public video: no phone number, no token, no call id, no safe words. Written before the code."""
import json
import re
import time

import pytest

from app import live
from tests.conftest import FakeLLM
from tests.test_judge_mode import on  # noqa: F401
from tests.test_no_dead_air import ADMIN, OPEN, Pickup
from tests.test_verified_guests import OPEN as CALLS
from tests.test_verified_guests import Call


@pytest.fixture(autouse=True)
def tidy(client):
    yield
    while OPEN:
        OPEN[-1].close()
    for c in list(CALLS):
        c.end()


def stage(client):
    r = client.get("/admin/stage", headers=ADMIN)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    return r.json()


def answered(client, app):
    app.state.llm = FakeLLM(["Nvidia is ", "down 7% today."])
    p = Pickup(client, app)
    p.verdict("human")
    p.reply()
    return p


def ask(p, text):
    p.send(type="prompt", voicePrompt=text, last=True)
    return p.reply()


def test_the_page_opens_for_anyone_and_holds_nothing(client):
    r = client.get("/stage")
    page = r.text
    assert r.status_code == 200 and "script-src 'nonce-" in r.headers["content-security-policy"] and "__NONCE__" not in page
    assert "innerHTML" not in page and "localStorage" not in page and "+1" not in page and "a" * 32 not in page
    assert 'type="password"' in page and "Simulated market data" in page
    for part in ("Phone", "Twilio ConversationRelay", "StockLens server", "AI model"):
        assert part in page, part


def test_the_data_needs_the_admin_token(client):
    assert client.get("/admin/stage").status_code == 401
    assert client.get("/admin/stage", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_nobody_on_the_line(client):
    assert stage(client) == {"live": False}


def test_one_turn_from_the_phone_to_the_model_and_back(client, app, owner_alert):
    p = answered(client, app)
    s = stage(client)
    assert s["live"] and s["about"] == "Alert call" and s["turn"]["n"] == 0
    ask(p, "Why did it move?")
    s = stage(client)
    t = s["turn"]
    assert t["n"] == 1 and list(t["steps"]) == ["server", "data", "model", "voice"]
    assert t["steps"]["server"] == 0 and sorted(t["steps"].values()) == list(t["steps"].values())
    assert [x["who"] for x in s["lines"][-2:]] == ["caller", "agent"] and s["lines"][-1]["text"].strip() == "Nvidia is down 7 percent today."
    p.over()


def test_an_answer_without_the_model_skips_it(client, app, owner_alert):
    p = answered(client, app)
    ask(p, "What is an ETF?")
    assert list(stage(client)["turn"]["steps"]) == ["server", "voice"]
    p.over()


def test_talking_shows_before_the_words_are_final(client, app, owner_alert):
    p = answered(client, app)
    p.send(type="prompt", voicePrompt="Why did", last=False)
    deadline = time.time() + 3
    while not stage(client)["hearing"] and time.time() < deadline:
        time.sleep(0.02)
    s = stage(client)
    assert s["hearing"] and "Why did" not in json.dumps(s)
    ask(p, "Why did it move?")
    assert not stage(client)["hearing"]
    p.over()


def test_being_cut_off_shows(client, app, owner_alert):
    p = answered(client, app)
    ask(p, "Why did it move?")
    p.send(type="interrupt", utteranceUntilInterrupt="Nvidia is")
    ask(p, "Is the market down too?")
    assert [x["cut"] for x in stage(client)["lines"] if x["who"] == "agent"][-2:] == [True, False]
    p.over()


def test_nothing_private_can_be_filmed(client, app, owner_alert):
    import asyncio

    from app import db
    p = answered(client, app)
    ask(p, "How do I know it's really you?")
    words = asyncio.run(db.safe_words(asyncio.run(db.owner_user("+12025550123")), "x y"))
    text = json.dumps(stage(client))
    assert words not in text and "Your safe words are (hidden)." in text
    assert p.sid not in text and p.sid[-6:] not in text and "+1" not in text and "5550123" not in text
    assert words not in json.dumps(client.get("/admin/live", headers=ADMIN).json())       # nor on the dashboard
    p.over()


def test_a_guests_call_is_never_on_it(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["Fine."])
    c = Call(on)
    c.say("My private question")
    assert stage(on) == {"live": False}
    live.start("CAweb", "inbound", "Hi", "key")                               # a visitor's browser call: theirs alone
    assert stage(on) == {"live": False}
    live.end("CAweb")
    c.end()


def test_the_newest_call_and_only_the_last_lines(client):
    live.start("CAold", "owner_inbound", "Old")
    live.CALLS["CAold"]["started_at"] -= 60
    live.start("CAnew", "alert", "New")
    for i in range(20):
        live.caller("CAnew", f"line {i}")
    s = stage(client)
    assert len(s["lines"]) <= 8 and s["lines"][-1]["text"] == "line 19"
    live.end("CAnew")
    live.end("CAold")


def test_it_is_gone_when_the_call_is_over(client, app, owner_alert):
    p = answered(client, app)
    p.over()
    deadline = time.time() + 5
    while stage(client)["live"] and time.time() < deadline:
        time.sleep(0.02)
    assert stage(client) == {"live": False} and live.CALLS == {}


def test_the_page_escapes_what_was_said(client):
    page = client.get("/stage").text
    assert "textContent" in page and not re.search(r"insertAdjacentHTML|outerHTML|document\.write", page)
