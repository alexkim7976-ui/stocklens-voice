"""N6: the connection between Twilio and this server breaks while the caller is still on the phone. The call
goes on where it was: same conversation, same open question, nothing said twice. If the server itself
restarted, it says so and never guesses what was agreed. Written before the code."""
import asyncio
import contextlib
import json
import time
import uuid

import pytest

from app import db
from app.config import get_settings
from app.voice import ws as ws_mod
from app.voice.session import SESSIONS
from app.worker.alert_watcher import OWNER_ON_LINE, USERS_ON_LINE
from tests.conftest import ACCOUNT, FakeLLM, post_signed, sign
from tests.test_no_dead_air import Pickup, wait_for

HEAD = {"x-twilio-signature": sign("wss://example.test/ws", {})}
LINES = []


class Line:
    """A phone call whose socket can break and come back, the way Twilio does it."""

    def __init__(self, client, frm="+12025550111", sid=None, dial=True):
        self.client, self.frm, self.sid = client, frm, sid or "CA" + uuid.uuid4().hex
        self.ctx = None
        LINES.append(self)
        if dial:
            post_signed(client, "/voice/incoming", {"CallSid": self.sid, "AccountSid": ACCOUNT, "From": frm})
            self.open()

    def open(self, **setup):
        self.ctx = self.client.websocket_connect("/ws", headers=HEAD)
        self.ws = self.ctx.__enter__()
        self.ws.send_text(json.dumps({"type": "setup", "callSid": self.sid, "accountSid": ACCOUNT, "from": self.frm, **setup}))
        return self

    def drop(self, code=1006):
        s = SESSIONS.get(self.sid)
        self.ws.close(code)
        end = time.monotonic() + 3                    # leaving earlier would cancel the server's side instead
        while s is not None and not (s.detached or s.finished) and time.monotonic() < end:
            time.sleep(0.01)
        self.ctx.__exit__(None, None, None)
        self.ctx = None

    def back(self):
        return self.open(connectionType="reconnect", reconnectAttempt=1)

    def send(self, **m):
        self.ws.send_text(json.dumps(m))

    def reply(self):
        out = []
        while True:
            m = self.ws.receive_json()
            if m.get("type") == "end":
                return "".join(out) + "<end>"
            out.append(m.get("token", ""))
            if m.get("last"):
                return "".join(out).strip()

    def say(self, text):
        self.send(type="prompt", voicePrompt=text, last=True)
        return self.reply()

    def row(self):
        return asyncio.run(db.get_call(self.sid))

    def ended(self):
        return self.row()["ended_at"] is not None


@pytest.fixture(autouse=True)
def tidy(client, monkeypatch):
    monkeypatch.setattr(ws_mod, "GRACE_S", 3.0)
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM rate_events")))       # one number, many calls
    yield
    for line in LINES:
        if line.ctx is not None:
            line.drop(1000)
    LINES.clear()
    wait_for(lambda: not SESSIONS, 10)


def alerts_of(sid):
    return asyncio.run(db.run(lambda c: [dict(r) for r in c.execute(
        "SELECT a.* FROM alerts a JOIN users u ON u.id=a.user_id WHERE u.guest_call=? AND a.status != 'deleted'", (sid,))]))


# ---------------- the same conversation goes on ----------------

@pytest.mark.parametrize("code", [1001, 1005, 1006, 1011, 1012, 1013])
def test_the_call_goes_on_where_it_was(client, app, code):
    c = Line(client)
    c.say("My first question")
    session = SESSIONS[c.sid]
    c.drop(code)
    assert wait_for(lambda: session.detached) and not c.ended() and SESSIONS[c.sid] is session
    c.back()
    c.say("My second question")
    assert SESSIONS[c.sid] is session
    seen = app.state.llm.calls[-1]
    assert [r for r, _ in seen] == ["user", "assistant", "user"] and seen[0][1] == "My first question"
    kinds = [e["kind"] for e in session.events]
    assert kinds.count("connected") == 1 and kinds.index("dropped") < kinds.index("reconnected")
    c.drop(1000)
    wait_for(c.ended)
    assert c.row()["turns"] == 2


def test_nothing_is_said_twice_and_nothing_is_lost(client, app):
    app.state.llm = FakeLLM(["First ", "second ", "third."], delay=0.25)
    c = Line(client)
    c.send(type="prompt", voicePrompt="Count", last=True)
    first = c.ws.receive_json()["token"]
    c.drop()
    time.sleep(1.0)                                   # the answer goes on while nobody is connected
    c.back()
    assert (first + c.reply()).split() == ["First", "second", "third."]


def test_an_open_question_is_still_open(client, app):
    c = Line(client)
    c.say("How is Tesla?")
    assert "Should I save that?" in c.say("Alert me if it drops another 2 percent")
    c.drop()
    c.back()
    assert c.say("Yes").startswith("Done, saved") and len(alerts_of(c.sid)) == 1


def test_who_you_proved_to_be_is_kept_while_the_server_ran(client, app, monkeypatch):
    monkeypatch.setattr(get_settings(), "owner_pin", "4821")
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM rate_events")))
    c = Line(client, frm="+12025550123")
    for d in "4821":
        c.send(type="dtmf", digit=d)
    assert "PIN accepted" in c.reply()
    c.drop()
    wait_for(lambda: SESSIONS[c.sid].detached)
    assert c.sid in OWNER_ON_LINE                      # still on the phone: alerts keep waiting
    c.back()
    c.say("Hello")
    assert SESSIONS[c.sid].verified_owner
    c.drop(1000)
    wait_for(lambda: c.sid not in OWNER_ON_LINE)


def test_twilio_noticed_first(client, app):
    """The new socket arrives while the old one still looks fine to us."""
    c = Line(client)
    c.say("My first question")
    session, old_ws, old_ctx = SESSIONS[c.sid], c.ws, c.ctx
    c.back()
    c.say("My second question")
    assert SESSIONS[c.sid] is session and session.turns == 2
    assert old_ws.receive()["type"] == "websocket.close"
    old_ctx.__exit__(None, None, None)
    time.sleep(0.2)
    assert not c.ended() and SESSIONS[c.sid] is session and not session.detached
    c.say("Third")


def test_it_can_happen_again_and_again(client, app):
    c = Line(client)
    for i in range(5):
        c.say(f"Question {i}")
        c.drop()
        c.back()
    c.say("Last")
    assert SESSIONS[c.sid].turns == 6


def test_quiet_while_the_line_is_down_is_not_the_callers_silence(client, app, monkeypatch):
    monkeypatch.setattr(get_settings(), "silence_seconds", 1)
    c = Line(client)
    s = SESSIONS[c.sid] if c.sid in SESSIONS else wait_for(lambda: SESSIONS.get(c.sid))
    s.quiet_since = time.monotonic()
    c.drop()
    time.sleep(2.0)
    assert not s.silence_asked and not s.ending
    c.back()


# ---------------- nobody comes back ----------------

def test_nobody_comes_back(client, app, monkeypatch):
    monkeypatch.setattr(ws_mod, "GRACE_S", 0.4)
    c = Line(client)
    c.say("Hi")
    c.drop()
    time.sleep(0.1)
    assert not c.ended()
    wait_for(c.ended, 3)
    wait_for(lambda: c.sid not in SESSIONS and c.sid not in ws_mod.ACTIVE)
    assert c.row()["turns"] == 1 and c.row()["end_reason"] == "caller_hangup"


@pytest.mark.parametrize("path", ["/voice/ended", "/voice/status"])
def test_twilio_says_the_call_is_over(client, app, monkeypatch, path):
    monkeypatch.setattr(ws_mod, "GRACE_S", 60)
    c = Line(client)
    c.say("Hi")
    c.drop()
    wait_for(lambda: SESSIONS[c.sid].detached)
    post_signed(client, path, {"CallSid": c.sid, "AccountSid": ACCOUNT, "CallStatus": "completed"})
    assert c.ended() and c.sid not in SESSIONS


@pytest.mark.parametrize("code", [1000, 1008])
def test_an_ordinary_hang_up_ends_at_once(client, app, monkeypatch, code):
    monkeypatch.setattr(ws_mod, "GRACE_S", 60)
    c = Line(client)
    c.say("Hi")
    c.drop(code)
    wait_for(c.ended, 2)


def test_after_goodbye_there_is_nothing_to_come_back_to(client, app, monkeypatch):
    monkeypatch.setattr(ws_mod, "GRACE_S", 60)
    c = Line(client)
    c.say("Goodbye")
    c.drop(1006)
    wait_for(c.ended, 2)


def test_switched_off_it_ends_as_before(client, app, monkeypatch):
    monkeypatch.setattr(ws_mod, "GRACE_S", 60)
    monkeypatch.setattr(get_settings(), "application_reconnect", False)
    c = Line(client)
    c.say("Hi")
    c.drop(1006)
    wait_for(c.ended, 2)


# ---------------- only Twilio, only this call ----------------

def refused(line_or_client, sid, headers=HEAD, **setup):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect) as e:
        with line_or_client.websocket_connect("/ws", headers=headers) as w:
            w.send_text(json.dumps({"type": "setup", "callSid": sid, "accountSid": ACCOUNT, "connectionType": "reconnect", **setup}))
            w.receive_text()
    return e.value.code


def test_a_stranger_cannot_take_over_a_call(client, app):
    c = Line(client)
    c.say("Hi")
    c.drop()
    session = wait_for(lambda: SESSIONS.get(c.sid))
    assert refused(client, c.sid, headers={"x-twilio-signature": "forged"}) == 1008
    assert refused(client, c.sid, accountSid="AC" + "9" * 32) == 1008
    assert refused(client, "CA" + "0" * 32) == 1008
    assert session.detached and SESSIONS[c.sid] is session


def test_a_finished_call_cannot_be_reopened(client, app):
    c = Line(client)
    c.say("Hi")
    c.drop(1000)
    wait_for(c.ended)
    assert refused(client, c.sid) == 1008


# ---------------- the server restarted ----------------

def restart(c):
    """What a new server process finds: the database, and nothing in memory."""
    wait_for(lambda: SESSIONS[c.sid].detached)
    s = SESSIONS.pop(c.sid)
    ws_mod.ACTIVE.pop(c.sid, None)
    OWNER_ON_LINE.discard(c.sid)
    for t in s.jobs:
        t.get_loop().call_soon_threadsafe(t.cancel)
    return s


def test_after_a_restart_it_says_so_and_remembers_the_stock(client, app):
    c = Line(client)
    c.say("How is Tesla?")
    c.drop(1012)
    old = restart(c)
    c.back()
    a = c.reply()
    assert a.startswith("Sorry, we got cut off for a moment.") and "Tesla" in a
    c.say("Why did it move?")
    assert SESSIONS[c.sid] is not old and SESSIONS[c.sid].recent_symbols == ["TSLA"]


def test_after_a_restart_an_old_question_is_not_answered(client, app):
    """The new session counts turns from the start, so an old proposal could look like a fresh one."""
    c = Line(client)
    c.say("Alert me if Tesla drops another 2 percent")
    c.drop(1012)
    restart(c)
    c.back()
    c.reply()
    c.say("Hello there")
    c.say("Yes")
    c.say("Yes")
    assert alerts_of(c.sid) == []


def test_after_a_restart_the_pin_is_asked_again(client, app, monkeypatch):
    monkeypatch.setattr(get_settings(), "owner_pin", "4821")
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM rate_events")))
    c = Line(client, frm="+12025550123")
    for d in "4821":
        c.send(type="dtmf", digit=d)
    c.reply()
    c.drop(1012)
    restart(c)
    c.back()
    c.reply()
    s = SESSIONS[c.sid]
    assert not s.verified_owner and not s.tool_ctx.is_owner and not s.tool_ctx.can_call and s._pin_open()


def test_after_a_restart_the_time_limit_still_counts_from_the_start(client, app, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_call_seconds", 100)
    c = Line(client)
    c.say("Hi")
    c.drop(1012)
    restart(c)
    asyncio.run(db.run(lambda x: x.execute("UPDATE calls SET created_at=created_at-99 WHERE call_sid=?", (c.sid,))))
    c.back()
    c.reply()
    assert c.reply().endswith("Goodbye!")


def test_after_a_restart_private_news_still_waits_for_a_person(client, app, owner_alert):
    p = Pickup(client, app, connect=False)
    c = Line(client, sid=p.sid, dial=False)
    c.open()
    wait_for(lambda: SESSIONS.get(c.sid))
    c.drop(1012)
    restart(c)
    c.back()
    s = wait_for(lambda: SESSIONS.get(c.sid))
    assert s.held is not None and s.out.empty()
    p.verdict("human")
    assert "Nvidia is down 7 percent" in c.reply()


def test_the_stock_is_forgotten_when_the_call_ends(client, app):
    c = Line(client)
    c.say("How is Tesla?")
    assert c.row()["live_symbols"] == '["TSLA"]'
    c.drop(1000)
    wait_for(c.ended)
    assert c.row()["live_symbols"] is None


# ---------------- if Twilio refuses the new settings ----------------

def ended(client, sid, **form):
    return post_signed(client, "/voice/ended", {"CallSid": sid, "AccountSid": ACCOUNT, **form}).text


def test_a_call_that_never_connected_is_tried_once_more_the_simple_way(client, app):
    sid = "CA" + uuid.uuid4().hex
    first = post_signed(client, "/voice/incoming", {"CallSid": sid, "AccountSid": ACCOUNT, "From": "+12025550111"}).text
    assert "turnDetection" in first and "applicationReconnect" in first
    again = ended(client, sid, SessionStatus="failed")
    assert "<ConversationRelay" in again and "turnDetection" not in again and "Failover" not in again
    assert "Ask me about a stock." in again and 'name="mode" value="inbound"' in again
    last = ended(client, sid, SessionStatus="failed")
    assert "<ConversationRelay" not in last and "<Say>Sorry" in last and "<Hangup" in last
    c = Line(client, sid=sid, dial=False).open()                          # and the simple way works
    c.say("Hi")


def test_a_call_we_placed_too(client, app, owner_alert):
    p = Pickup(client, app, connect=False)
    again = ended(client, p.sid, SessionStatus="failed")
    assert "with the stock alert you asked for" in again and "applicationReconnect" not in again
    assert 'welcomeGreetingInterruptible="none"' in again


def test_a_call_that_was_connected_is_not_started_again(client, app):
    c = Line(client)
    c.say("Hi")
    c.drop()
    x = ended(client, c.sid, SessionStatus="failed")
    assert "<ConversationRelay" not in x and "<Say>Sorry" in x


def test_an_ordinary_end_just_hangs_up(client, app):
    c = Line(client)
    c.say("Goodbye")
    c.drop(1000)
    x = ended(client, c.sid, SessionStatus="ended", HandoffData='{"reason": "caller_goodbye"}')
    assert "<Say>" not in x and "<Hangup" in x


def test_only_so_many_calls_are_remembered_for_that(client, app):
    from app.voice import twiml
    for i in range(300):
        twiml.remember(f"CAx{i}", "Hi", {}, "any")
    assert len(twiml.NOT_CONNECTED) <= 200


def test_nobody_is_left_on_the_line_list(client, app):
    assert not USERS_ON_LINE or all(isinstance(u, int) for u in USERS_ON_LINE)


def test_the_word_that_was_being_sent_when_it_broke_is_sent_again():
    from app.voice.session import CallSession

    class Broken:
        async def send_json(self, m):
            raise RuntimeError("connection closed")

    class Good:
        def __init__(self):
            self.got = []

        async def send_json(self, m):
            self.got.append(m["token"])

    async def go():
        s = CallSession(Broken(), "CA1", "inbound", None)
        s._emit(None, "One", False)
        s._emit(None, "two", True)
        await asyncio.wait_for(s.writer(), 2)
        s.ws = Good()
        pen = asyncio.create_task(s.writer())
        await asyncio.sleep(0.05)
        await s.close()
        await asyncio.wait_for(pen, 2)
        return s.ws.got
    assert asyncio.run(go()) == ["One", "two"]


def test_the_call_is_written_down_even_if_its_handler_is_stopped(client, app):
    c = Line(client)
    c.say("Hi")
    c.ctx.__exit__(None, None, None)                   # no goodbye: the test client cancels the server's handler
    c.ctx = None
    wait_for(c.ended)


@pytest.mark.breaks
@pytest.mark.parametrize("part", ["_attach", "_start"])
def test_trouble_while_connecting_never_leaves_a_call_open_forever(client, app, monkeypatch, part):
    """Found by running the whole suite again and again: a call whose connection broke once more in the
    middle of coming back belonged to nobody, and was never ended."""
    monkeypatch.setattr(ws_mod, "GRACE_S", 0.3)
    c = Line(client)
    c.say("Hi")
    if part == "_attach":
        c.drop()
    real = getattr(ws_mod, part)

    async def breaks(*a, **k):
        await real(*a, **k)
        raise RuntimeError("boom")
    monkeypatch.setattr(ws_mod, part, breaks)
    second = Line(client, sid=c.sid, dial=False)
    if part == "_attach":
        second.back()
    else:
        second.open()
    wait_for(lambda: c.sid not in SESSIONS and c.ended(), 5)
    for line in (second, c):
        if line.ctx is not None:
            with contextlib.suppress(Exception):       # the server's side is gone already, noisily
                line.ctx.__exit__(None, None, None)
            line.ctx = None
