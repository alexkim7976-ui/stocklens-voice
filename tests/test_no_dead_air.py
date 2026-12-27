"""On 2026-12-26 a real test call was picked up and hung up after 6 seconds of silence: Twilio held the
call until it had decided "person or voicemail?", and only then asked us what to say. Now the
opening words come at once, and what is private waits for the verdict. Written before the fix."""
import asyncio
import json
import time
import uuid

import pytest

from app import db
from app.config import get_settings
from app.voice.outbound import place_call
from app.voice.session import SESSIONS
from app.worker.alert_watcher import check_once
from tests.conftest import ACCOUNT, hang_up, post_signed, sign

ADMIN = {"Authorization": "Bearer " + "a" * 32}


def status_of(alert_id):
    return asyncio.run(db.run(lambda c: dict(c.execute("SELECT * FROM alerts WHERE id=?", (alert_id,)).fetchone())))


OPEN: list["Pickup"] = []


@pytest.fixture(autouse=True)
def close_what_a_failed_test_left_open(client):
    """An open WebSocket keeps the test server alive: without this, one failure hangs the whole run
    (GitHub, 2026-12-27: ten silent minutes instead of an error message)."""
    yield
    while OPEN:
        OPEN[-1].close()


def wait_for(what, timeout_s=10.0):
    end = time.monotonic() + timeout_s
    while not (found := what()):
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.02)
    return found


class Pickup:
    """The owner's phone rings with an alert, and someone (or something) answers."""

    def __init__(self, client, app, connect=True):
        client.post("/admin/market", json={"symbol": "NVDA", "change_pct": -7, "minutes": 60}, headers=ADMIN)
        asyncio.run(check_once(app.state.twilio, force=True))
        self.client, self.sid = client, "CA" + uuid.uuid4().hex
        self.job = app.state.twilio.calls.created[-1]["url"].split("job=")[1]
        self.twiml = post_signed(client, "/voice/outbound-answer", {"CallSid": self.sid, "AccountSid": ACCOUNT}, f"job={self.job}").text
        if connect:
            self.connect()

    def connect(self):
        self.ctx = self.client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})})
        self.ws = self.ctx.__enter__()
        OPEN.append(self)
        self.ws.send_text(json.dumps({"type": "setup", "callSid": self.sid, "accountSid": ACCOUNT}))

    def close(self):
        if self in OPEN:
            OPEN.remove(self)
            hang_up(self.ws)
            self.ctx.__exit__(None, None, None)

    def verdict(self, answered_by, sid=None):
        return post_signed(self.client, "/voice/answered-by", {"CallSid": sid or self.sid, "AccountSid": ACCOUNT,
                                                               "AnsweredBy": answered_by}, f"job={self.job}")

    def send(self, **msg):
        self.ws.send_text(json.dumps(msg))

    def reply(self):
        out = []
        while True:
            m = self.ws.receive_json()
            if m.get("type") == "end":
                return "".join(out) + "<end>"
            out.append(m.get("token", ""))
            if m.get("last"):
                return "".join(out).strip()

    def over(self, status="completed"):
        self.close()
        post_signed(self.client, "/voice/status", {"CallSid": self.sid, "CallStatus": status}, f"job={self.job}")


def test_twilio_is_asked_not_to_hold_the_call(client, app):
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM rate_events")))
    asyncio.run(place_call(app.state.twilio, "+12025550123", "outbound_test"))
    k = app.state.twilio.calls.created[-1]
    assert k["machine_detection"] == "Enable" and k["async_amd"] == "true"
    assert k["async_amd_status_callback"].startswith("https://example.test/voice/answered-by?job=")
    assert k["machine_detection_silence_timeout"] <= 3000                     # a person who says nothing isn't left waiting


def test_the_opening_is_immediate_and_says_nothing_private(client, app, owner_alert):
    p = Pickup(client, app, connect=False)
    assert "<ConversationRelay" in p.twiml and "StockLens Voice" in p.twiml and "AI" in p.twiml
    greeting = p.twiml.split('welcomeGreeting="')[1].split('"')[0]
    assert "Nvidia" not in greeting and "percent" not in greeting


@pytest.mark.parametrize("verdict", ["human", "unknown"])
def test_a_person_hears_the_details_after_the_verdict(client, app, owner_alert, verdict):
    p = Pickup(client, app)
    p.send(type="prompt", voicePrompt="Hello?", last=True)                    # not a question for the model
    time.sleep(0.05)
    p.verdict(verdict)
    a = p.reply()
    assert "In simulated data, Nvidia is down 7 percent" in a and "demo alert" not in a, a   # who is calling was said already
    assert a.startswith("Your safe words are" if verdict == "human" else "To check that it's really me"), a
    p.send(type="prompt", voicePrompt="Tell me more", last=True)
    assert p.reply()                                                          # and the conversation goes on
    p.over()
    assert status_of(owner_alert)["last_result"] == "answered"


def test_the_verdict_may_come_before_the_conversation_connects(client, app, owner_alert):
    p = Pickup(client, app, connect=False)
    p.verdict("human")
    p.connect()
    assert "Nvidia" in p.reply()
    p.over()


@pytest.mark.parametrize("early", [True, False])
def test_voicemail_hears_no_details_and_counts_as_unanswered(client, app, owner_alert, early):
    p = Pickup(client, app, connect=not early)
    p.verdict("machine_start")
    if early:
        p.connect()
    a = p.reply() + p.reply()
    assert "Nvidia" not in a and "percent" not in a and a.endswith("<end>")
    p.over()
    assert status_of(owner_alert)["last_result"] == "no_answer"


def test_hanging_up_before_the_details_counts_as_unanswered(client, app, owner_alert):
    p = Pickup(client, app)
    p.over()
    st = status_of(owner_alert)
    assert st["last_result"] == "no_answer" and st["status"] == "armed"       # so it is tried again


def test_without_a_verdict_the_details_come_anyway(client, app, owner_alert, monkeypatch):
    monkeypatch.setattr("app.voice.session.SCREEN_MAX_S", 0.2)
    p = Pickup(client, app)
    assert "Nvidia" in p.reply()
    p.verdict("human")                                                        # late: nothing is said twice
    p.send(type="prompt", voicePrompt="Tell me more", last=True)
    assert "Nvidia" not in p.reply()
    p.over()


def test_a_key_press_proves_a_person(client, app, owner_alert):
    p = Pickup(client, app)
    p.send(type="dtmf", digit="1")
    assert "Nvidia" in p.reply()
    p.over()


def test_waiting_is_not_silence(client, app, owner_alert, monkeypatch):
    monkeypatch.setattr(get_settings(), "silence_seconds", 1)
    p = Pickup(client, app)
    s = wait_for(lambda: SESSIONS.get(p.sid))
    s.quiet_since = 0
    time.sleep(0.5)
    p.verdict("human")
    assert "Nvidia" in p.reply()
    p.over()


def test_the_test_call_has_nothing_private_so_it_speaks_at_once(client, app):
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM rate_events")))
    asyncio.run(place_call(app.state.twilio, "+12025550123", "outbound_test"))
    job = app.state.twilio.calls.created[-1]["url"].split("job=")[1]
    t = post_signed(client, "/voice/outbound-answer", {"CallSid": "CA" + uuid.uuid4().hex, "AccountSid": ACCOUNT}, f"job={job}").text
    assert "Can you hear me okay" in t


def test_only_twilio_can_give_the_verdict_and_only_for_that_call(client, app, owner_alert):
    p = Pickup(client, app)
    assert client.post(f"/voice/answered-by?job={p.job}", data={"CallSid": p.sid, "AnsweredBy": "human"}).status_code == 403
    p.verdict("human", sid="CA" + "0" * 32)                                   # someone else's call
    assert asyncio.run(db.get_call(p.sid))["screening"] == 1
    p.verdict("human")
    assert "Nvidia" in p.reply()
    p.over()


def test_with_detection_off_everything_is_said_at_once(client, app, owner_alert, monkeypatch):
    monkeypatch.setattr(get_settings(), "machine_detection", "off")
    p = Pickup(client, app, connect=False)
    assert "Nvidia" in p.twiml


@pytest.mark.parametrize("talked", [False, True])
def test_a_test_call_ends_on_voicemail_but_not_in_the_middle_of_a_conversation(client, app, owner_alert, talked):
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM rate_events")))
    asyncio.run(place_call(app.state.twilio, "+12025550123", "outbound_test"))
    p = Pickup.__new__(Pickup)
    p.client, p.sid = client, "CA" + uuid.uuid4().hex
    p.job = app.state.twilio.calls.created[-1]["url"].split("job=")[1]
    post_signed(client, "/voice/outbound-answer", {"CallSid": p.sid, "AccountSid": ACCOUNT}, f"job={p.job}")
    p.connect()
    if talked:
        p.send(type="prompt", voicePrompt="Yes, how is Apple?", last=True)
        p.reply()
        p.verdict("machine_start")                                            # Twilio's guess was wrong
        p.send(type="prompt", voicePrompt="Goodbye", last=True)
        assert "Goodbye!" in p.reply()
    else:
        p.verdict("machine_start")
        assert (p.reply() + p.reply()).endswith("<end>")
    p.over()


def test_nine_while_waiting_still_stops_the_calls_to_a_guest():
    from app.voice.session import OPENINGS, CallSession
    s = CallSession(None, "CA9", "guest_alert", None, user_id=1, opening=OPENINGS["guest_alert"],
                    greeting="StockLens demo alert. In simulated data, Nvidia is down 7%.")
    done = []

    async def go():
        async def opted_out():
            done.append(True)
        s._opt_out = opted_out
        await s.on_dtmf("9")
    asyncio.run(go())
    assert done and s.held is None


def test_briefings_wait_too_and_do_not_introduce_themselves_twice():
    from app.voice.session import OPENINGS, CallSession
    s = CallSession(None, "CA8", "briefing", None, user_id=1, opening=OPENINGS["briefing"],
                    greeting="Good morning, this is your StockLens demo briefing. In simulated data today, Meta is up 2%.")
    assert s.held == "In simulated data today, Meta is up 2 percent."


def test_the_details_are_on_their_way_before_the_database_is_told(monkeypatch):
    """With a slow database, a "Hello?" at that moment was answered before the reason for the call."""
    from app.voice.session import OPENINGS, CallSession
    s = CallSession(None, "CA7", "alert", None, user_id=1, opening=OPENINGS["alert"],
                    greeting="StockLens demo alert. In simulated data, Nvidia is down 7%.")
    waiting = []

    async def slow(call_sid):
        waiting.append(s.out.qsize())
    monkeypatch.setattr(db, "end_screening", slow)
    asyncio.run(s.on_verdict("human"))
    assert waiting == [1]


@pytest.mark.parametrize("how", ["key", "words"])
def test_a_late_wrong_verdict_does_not_ring_the_person_again(client, app, owner_alert, monkeypatch, how):
    """Someone answered and talked, then Twilio guessed "machine": they heard the alert."""
    monkeypatch.setattr("app.voice.session.SCREEN_MAX_S", 0.1)
    p = Pickup(client, app)
    if how == "key":
        p.send(type="dtmf", digit="1")
    assert "Nvidia" in p.reply()
    if how == "words":
        p.send(type="prompt", voicePrompt="Tell me more", last=True)
        p.reply()
    p.verdict("machine_start")
    p.over()
    assert status_of(owner_alert)["last_result"] == "answered"


def test_a_late_verdict_on_a_silent_line_is_believed(client, app, owner_alert, monkeypatch):
    monkeypatch.setattr("app.voice.session.SCREEN_MAX_S", 0.1)
    p = Pickup(client, app)
    p.reply()
    p.verdict("machine_start")
    assert (p.reply() + p.reply()).endswith("<end>")                          # don't talk to a voicemail box
    p.over()
    assert status_of(owner_alert)["last_result"] == "no_answer"
