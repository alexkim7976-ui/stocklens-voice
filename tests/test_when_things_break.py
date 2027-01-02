"""What a caller hears when something of ours breaks: the database, a webhook, a watcher, any function at all. Before this, one
error ended the whole call in silence. The rules: the call goes on, nothing is called done that wasn't, a "stop calling me" holds
anyway, nobody gets a right half-way, and the words of the error stay out of the call and the log."""
import asyncio
import inspect
import json
import logging
import sqlite3
import time
import uuid

import pytest
from starlette.websockets import WebSocketDisconnect

from app import db
from app.agent.i18n import line
from app.config import get_settings
from app.logutil import brief
from app.privacy import PhoneNumber
from app.voice import optouts, routes
from app.voice import session as session_mod
from app.voice import ws as ws_mod
from app.voice.outbound import OutboundError, place_call
from app.voice.session import SESSIONS, CallSession
from tests.conftest import ACCOUNT, FakeLLM, post_signed
from tests.test_judge_mode import on  # noqa: F401
from tests.test_no_dead_air import OPEN, Pickup, wait_for
from tests.test_verified_guests import CODE, GUEST, OWNER, Call, verify
from tests.test_verified_guests import OPEN as CALLS

pytestmark = pytest.mark.breaks
SECRET = "my card is 4111 1111 1111 1111"
AGAIN = {line("trouble"), line("fallback")}


class Switch:
    def __init__(self, monkeypatch):
        self.off, self.only, self.times, real = False, None, None, db._run

        def maybe(fn, *args):
            if self.off and (self.only is None or self.only in fn.__qualname__) and (self.times is None or self.times > 0):
                self.times = None if self.times is None else self.times - 1
                raise sqlite3.OperationalError("database is locked: " + SECRET)
            return real(fn, *args)
        monkeypatch.setattr(db, "_run", maybe)

    def __enter__(self):
        self.off = True

    def __exit__(self, *a):
        self.off, self.only, self.times = False, None, None


@pytest.fixture
def down(on, app, monkeypatch):  # noqa: F811
    """with down: ... the database can't be used."""
    monkeypatch.setattr(ws_mod, "WRITE_AGAIN_S", (0.05,) * 60)
    monkeypatch.setattr(ws_mod, "WATCHER_REST_S", 0.05)
    monkeypatch.setattr(optouts, "RETRY_S", (0.05,))
    yield Switch(monkeypatch)
    while OPEN:
        OPEN[-1].close()
    wait_for(lambda: not optouts.UNWRITTEN)
    routes.NOT_TOLD.clear()


def session(c):
    return wait_for(lambda: SESSIONS.get(c.sid))


def refused(c):
    """The server closed the socket: why."""
    with pytest.raises(WebSocketDisconnect) as e:
        c.ws.receive_json()
    c.ctx.__exit__(None, None, None)
    CALLS.remove(c)
    return e.value.code


def key(c, k):
    c.ws.send_text(json.dumps({"type": "dtmf", "digit": k}))
    return heard(c)


def heard(c):
    """One whole reply, and "<end>" if we hung up."""
    out = []
    while True:
        m = c.ws.receive_json()
        if m["type"] == "end":
            return "".join(out).strip() + "<end>"
        out.append(m.get("token", ""))
        if m.get("last") and not session(c).ending:
            return "".join(out).strip()


def say(c, text):
    c.ws.send_text(json.dumps({"type": "prompt", "voicePrompt": text, "last": True}))
    return heard(c)


def saved(c):
    return len(asyncio.run(db.list_alerts(session(c).user_id)))


# ---------------- the database ----------------

NEEDS_NO_DATABASE = {"What can you do?": "You can say", "Give me my receipt": "no recording", "Make a mistake": "made up",
                     "How do I know it's really you?": "safe words", "Speak slower": "", "Hold on": "take your time"}


@pytest.mark.parametrize("words", ["How is Tesla doing?", "Alert me if Nvidia drops 5 percent", "Yes", "What alerts do I have?", "Say that again",
                                   "I'm back", "Show me", "Did you just call me?", "What did I miss?", "Call my phone", "Judge demo",
                                   "When did it start falling?", "What is an ETF?", "Call me again if it drops another 2 percent", *NEEDS_NO_DATABASE])
def test_the_call_goes_on(on, down, words):  # noqa: F811
    c = Call(on)
    c.say("How is Nvidia doing?")
    with down:
        said = say(c, words)
    assert said and not said.endswith("<end>") and SECRET not in said and "database" not in said
    if words in NEEDS_NO_DATABASE:
        assert said not in AGAIN and NEEDS_NO_DATABASE[words].lower() in said.lower()
    assert say(c, "How is Apple doing?") == "Okay"                                  # the hiccup is over
    c.end()


def test_goodbye_is_a_goodbye_anyway_and_the_call_is_written_down_later(on, down):  # noqa: F811
    c = Call(on)
    c.say("How is Nvidia doing?")
    with down:
        assert say(c, "Thanks, goodbye").endswith("<end>")
        c.ws.close()
        wait_for(lambda: c.sid not in SESSIONS)
        time.sleep(0.2)
    wait_for(lambda: asyncio.run(db.get_call(c.sid))["ended_at"])
    assert asyncio.run(db.get_call(c.sid))["end_reason"] == "caller_goodbye"
    c.end()


def test_if_it_keeps_breaking_the_call_ends_with_words(on, down):  # noqa: F811
    c = Call(on)
    session(c)
    with down:
        assert [say(c, "Show me"), say(c, "Show me")] == [line("trouble")] * 2
        assert say(c, "Show me") == line("trouble_end") + "<end>"
    c.end()


def test_something_that_worked_in_between_starts_the_count_again(on, down):  # noqa: F811
    c = Call(on)
    session(c)
    for _ in range(4):
        with down:
            assert say(c, "Show me") == line("trouble")
        assert say(c, "How is Apple doing?") == "Okay"
    c.end()


def test_the_practice_too(on, down):  # noqa: F811
    c = Call(on)
    session(c)
    with down:
        assert "practice" in say(c, "Practice a scam call").lower()
        assert "security team" in heard(c)
        say(c, "I don't give codes to anyone")
    c.end()


# ---------------- a yes, and what was really saved ----------------

def test_a_yes_that_was_lost_is_asked_for_again_and_then_saved_once(on, down):  # noqa: F811
    c = Call(on)
    c.say("Alert me if Nvidia drops 5 percent")
    with down:
        assert say(c, "Yes") in AGAIN
    assert saved(c) == 0
    again = say(c, "Yes")
    assert "Nvidia" in again and again.endswith("?") and saved(c) == 0             # not on a yes this late
    say(c, "Yes")
    assert saved(c) == 1
    c.end()


def test_a_no_that_was_lost_is_a_no(on, down):  # noqa: F811
    c = Call(on)
    c.say("Alert me if Nvidia drops 5 percent")
    with down:
        say(c, "No")
    say(c, "No")
    say(c, "Yes")
    assert saved(c) == 0
    c.end()


def test_once_saved_it_is_never_taken_back(on, down):  # noqa: F811
    """It was saved, then the note about calls could not be looked up: "Sorry, could you say that again?", and a second yes got silence."""
    c = Call(on)
    c.say("Alert me if Nvidia drops 5 percent")
    down.only = "opted_out"
    with down:
        said = say(c, "Yes")
    assert said not in AGAIN and "Nvidia" in said and saved(c) == 1
    c.end()


@pytest.mark.parametrize("broke", ["Judge demo", "What can you do?", "Give me my receipt", "Show me"])
def test_a_yes_after_trouble_answers_no_older_question(on, down, broke):  # noqa: F811
    c = Call(on)
    c.say("Alert me if Nvidia drops 5 percent")
    with down:
        say(c, broke)
    say(c, "Yes")
    assert saved(c) == 0
    c.end()


# ---------------- rights are given whole or not at all ----------------

def test_half_an_owner_is_no_owner(on, app, down, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "owner_pin", "4826")
    c = Call(on, frm=OWNER)
    session(c)
    down.only = "owner_user"
    with down:
        for d in "482":
            c.ws.send_text(json.dumps({"type": "dtmf", "digit": d}))
        assert key(c, "6") == line("trouble")
    s = session(c)
    assert not s.verified_owner and not s.tool_ctx.is_owner and c.sid not in ws_mod.OWNER_ON_LINE
    for d in "482":
        c.ws.send_text(json.dumps({"type": "dtmf", "digit": d}))
    assert key(c, "6").startswith("PIN accepted") and s.tool_ctx.is_owner            # and they can try again
    c.end()


def test_no_pin_is_compared_while_wrong_ones_cant_be_counted(on, down, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "owner_pin", "4826")
    c = Call(on, frm=OWNER)
    session(c)
    down.only = "rate"
    with down:
        for d in "482":
            c.ws.send_text(json.dumps({"type": "dtmf", "digit": d}))
        assert key(c, "6") == line("trouble")
    assert not session(c).verified_owner
    c.end()


def test_a_code_works_once_so_a_hiccup_does_not_cost_them_a_second_text(on, app, down):  # noqa: F811
    c = Call(on)
    for words in ("Call my phone", "Yes"):
        c.say(words)
    down.only, down.times = "verify_phone", 1
    with down:
        for d in CODE[:-1]:
            c.ws.send_text(json.dumps({"type": "dtmf", "digit": d}))
        assert key(c, CODE[-1]).startswith("Your phone is verified")
    c.end()


def test_a_phone_that_was_not_written_down_is_not_called(on, app, down):  # noqa: F811
    c = Call(on)
    for words in ("Call my phone", "Yes"):
        c.say(words)
    down.only = "verify_phone"
    with down:
        for d in CODE[:-1]:
            c.ws.send_text(json.dumps({"type": "dtmf", "digit": d}))
        assert key(c, CODE[-1]) == line("trouble")
    assert not session(c).verified_guest and not session(c).tool_ctx.can_call
    c.end()


# ---------------- "stop calling me" ----------------

def test_stop_holds_at_once_and_is_written_down_later(on, app, down):  # noqa: F811
    c = Call(on)
    for words in ("Alert me if Nvidia drops 5 percent", "Yes", "Call my phone", "Yes"):
        c.say(words)
    c.keys(CODE)
    with down:
        said = say(c, "Stop calling me")
        assert said == line("opted_out_unsaved") and "won't call you" in said
        assert not session(c).tool_ctx.can_call and optouts.UNWRITTEN
    placed = len(app.state.twilio.calls.created)
    wait_for(lambda: not optouts.UNWRITTEN)
    assert not asyncio.run(db.is_verified(GUEST, time.time()))
    assert len(app.state.twilio.calls.created) == placed
    c.end()


def test_nobody_is_called_while_their_stop_waits_to_be_written(on, app, down, monkeypatch):  # noqa: F811
    verify(on)[0].end()
    monkeypatch.setattr(optouts, "stopped", lambda phone: phone == GUEST)
    with pytest.raises(OutboundError):
        asyncio.run(place_call(app.state.twilio, GUEST, "alert", {}, guest=True))
    assert asyncio.run(session_mod.phone_blocker(PhoneNumber(GUEST), app.state.twilio))["error"] == "opted_out"      # nor verified again


def test_stop_and_nine_on_a_call_we_placed(client, app, down, owner_alert):
    """The same when the verdict about voicemail was still open."""
    p = Pickup(client, app)
    session(p)
    with down:
        p.verdict("human")
        said = p.reply()
    assert "Nvidia" in said or "nvidia" in said.lower()                             # the news is told, database or not


# ---------------- the phone rings ----------------

def ring(client, path="/voice/incoming", query="", **form):
    return post_signed(client, path, {"CallSid": "CA" + uuid.uuid4().hex, "AccountSid": ACCOUNT, "From": GUEST, **form}, query)


def test_we_ask_for_a_moment_and_try_once_more(on, down):  # noqa: F811
    with down:
        first = ring(on)
        assert first.status_code == 200 and f"<Say>{line('trouble_wait')}</Say>" in first.text
        assert "https://example.test/voice/incoming?again=1</Redirect>" in first.text
        last = ring(on, query="again=1")
        assert "has to" not in last.text and "<Hangup" in last.text and "<Redirect" not in last.text and "please try again" in last.text.lower()
        assert SECRET not in first.text + last.text
    assert "<ConversationRelay" in ring(on, query="again=1").text


def test_a_refusal_stays_a_refusal(on, down):  # noqa: F811
    with down:
        assert ring(on, AccountSid="ACsomebodyelse").status_code == 403
        assert on.post("/voice/incoming", data={"From": GUEST}).status_code == 403
        assert on.post("/voice/incoming?again=1", data={"From": GUEST}).status_code == 403


@pytest.mark.parametrize("path", ["/voice/incoming", "/voice/judge-gate", "/voice/outbound-answer?job=x", "/voice/ended", "/voice/status", "/voice/answered-by"])
def test_a_stranger_with_a_broken_form_gets_no_words_of_ours(on, path):  # noqa: F811
    """Found by the random requests in test_fuzz_calls.py: a form that can't be read was answered like an error of ours."""
    r = on.post(path, content=b"--x\r\nnonsense", headers={"Content-Type": "multipart/form-data; boundary=x"})
    assert r.status_code in (400, 403) and "<Say>" not in r.text


def test_a_slow_answer_is_not_left_to_twilios_error_message(on, monkeypatch):  # noqa: F811
    monkeypatch.setattr(routes, "ANSWER_WITHIN_S", 0.1)

    async def slow(*a, **k):
        await asyncio.sleep(5)
    monkeypatch.setattr(db, "rate_allow", slow)
    t0 = time.monotonic()
    assert line("trouble_wait") in ring(on).text and time.monotonic() - t0 < 2


@pytest.mark.parametrize("path", ["/voice/judge-gate", "/voice/ended", "/voice/status", "/voice/answered-by", "/voice/outbound-answer"])
def test_no_webhook_answers_with_a_stack_or_silence(on, down, path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "judge_code", "482913")
    with down:
        r = ring(on, path, query="job=x", Digits="111111", CallStatus="completed", SessionStatus="failed", AnsweredBy="human")
    assert SECRET not in r.text and "Error" not in r.text
    assert r.status_code in (204, 503) if path in ("/voice/status", "/voice/answered-by") else r.status_code == 200 and "<Hangup" in r.text


def test_an_alert_we_could_not_tell_them_about_is_not_heard(client, app, down, owner_alert):
    """The phone was answered, then we broke down. The alert counted as heard, and nobody ever called again."""
    down.only = "register_call"
    with down:
        p = Pickup(client, app, connect=False)
    assert line("trouble_called") in p.twiml and "Nvidia" not in p.twiml
    post_signed(client, "/voice/status", {"CallSid": p.sid, "CallStatus": "completed"}, f"job={p.job}")
    alert = asyncio.run(db.run(lambda c: dict(c.execute("SELECT * FROM alerts WHERE id=?", (owner_alert,)).fetchone())))
    assert alert["last_result"] != "answered" and alert["status"] == "armed"


def test_nor_when_the_conversation_never_started(client, app, owner_alert):
    p = Pickup(client, app, connect=False)
    for _ in range(2):
        post_signed(client, "/voice/ended", {"CallSid": p.sid, "AccountSid": ACCOUNT, "SessionStatus": "failed"})
    post_signed(client, "/voice/status", {"CallSid": p.sid, "CallStatus": "completed"}, f"job={p.job}")
    alert = asyncio.run(db.run(lambda c: dict(c.execute("SELECT * FROM alerts WHERE id=?", (owner_alert,)).fetchone())))
    assert alert["last_result"] != "answered" and alert["status"] == "armed"


def test_the_line_opens_and_we_break_down_so_it_is_tried_once_more(on, app, down, monkeypatch):  # noqa: F811
    sid = "CA" + uuid.uuid4().hex
    post_signed(on, "/voice/incoming", {"CallSid": sid, "AccountSid": ACCOUNT, "From": GUEST})
    down.only = "guest_user"
    with down:
        c = Call(on, sid=sid, dial=False)
        assert refused(c) == 1011
    assert sid not in ws_mod.ACTIVE and sid not in SESSIONS
    again = post_signed(on, "/voice/ended", {"CallSid": sid, "AccountSid": ACCOUNT, "SessionStatus": "failed"}).text
    assert "<ConversationRelay" in again
    c = Call(on, sid=sid, dial=False)
    assert say(c, "How is Apple doing?") == "Okay"
    c.end()


def test_a_call_that_never_started_is_closed_in_the_end(on, down, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ws_mod, "GRACE_S", 0.1)
    sid = "CA" + uuid.uuid4().hex
    post_signed(on, "/voice/incoming", {"CallSid": sid, "AccountSid": ACCOUNT, "From": GUEST})
    down.only = "guest_user"
    with down:
        c = Call(on, sid=sid, dial=False)
        refused(c)
    assert wait_for(lambda: asyncio.run(db.get_call(sid))["end_reason"]) == "trouble"


@pytest.mark.parametrize("method,path", [("POST", "/call/token"), ("GET", "/admin/stats"), ("GET", "/status.json"), ("GET", "/"), ("GET", "/call"), ("GET", "/readyz")])
def test_pages_say_little_when_they_cannot(on, down, monkeypatch, method, path):  # noqa: F811
    for k in ("twilio_api_key_sid", "twilio_api_key_secret", "twilio_twiml_app_sid"):
        monkeypatch.setattr(get_settings(), k, "SK" + "1" * 32)
    with down:
        r = on.request(method, path, headers={"Authorization": "Bearer " + "a" * 32})
    assert SECRET not in r.text and "sqlite" not in r.text.lower() and "Traceback" not in r.text and "token" not in r.json() if path == "/call/token" else True
    assert r.status_code in (200, 404, 503)


# ---------------- any function at all ----------------

LEAVE = {"event", "_emit", "writer", "close", "metrics", "trouble", "_best_effort", "end", "_reply"}      # below, one by one
HANDLERS = [n for n, f in vars(CallSession).items() if inspect.isfunction(f) and not n.startswith("__") and n not in LEAVE]
PLAY = ["How is Tesla doing?", "Alert me if Nvidia drops 5 percent", "Yes", "Say that again", "Speak slower", "Hold on", "I'm back", "What can you do?",
        "Show me", "Practice a scam call", "Stop", "Make a mistake", "Give me my receipt", "Did you just call me?", "What did I miss?",
        "How do I know it's really you?", "Call my phone", "Yes", "0", "1", "Stop calling me"]


class Socket:
    """Twilio's end of the line, without a server in between, so that nothing said is a result too."""

    def __init__(self):
        self.to_us, self.said, self.over = asyncio.Queue(), [], False

    async def receive_text(self):
        return await self.to_us.get()

    async def send_json(self, m):
        self.said.append(m.get("token", ""))
        self.over = self.over or m["type"] == "end"

    async def says(self, text):
        self.said.clear()
        m = {"type": "dtmf", "digit": text} if len(text) == 1 else {"type": "prompt", "voicePrompt": text, "last": True}
        self.to_us.put_nowait(json.dumps(m))
        for _ in range(100):
            await asyncio.sleep(0.01)
            if "".join(self.said).strip():
                break
        await asyncio.sleep(0.03)
        return "".join(self.said).strip()


@pytest.mark.parametrize("name", HANDLERS)
def test_a_bug_anywhere_costs_one_answer_and_not_the_call(on, app, name, caplog):  # noqa: F811
    f, hit = getattr(CallSession, name), []

    def once():
        if not hit:
            hit.append(1)
            raise KeyError(SECRET)

    async def go():
        sid, ws = "CA" + uuid.uuid4().hex, Socket()
        await db.register_call(sid, "inbound", "inbound")
        s = CallSession(ws, sid, "inbound", app.state.llm, user_id=await db.guest_user(sid), caller=PhoneNumber(GUEST), twilio=app.state.twilio)
        s.call, s.silence_s = await db.get_call(sid), 0
        s.pen = asyncio.create_task(s.writer())
        SESSIONS[sid] = s
        if inspect.iscoroutinefunction(f):
            async def broken(*a, **k):
                once()
                return await f(s, *a, **k)
        else:
            def broken(*a, **k):
                once()
                return f(s, *a, **k)
        setattr(s, name, broken)
        line_ = asyncio.create_task(ws_mod._listen(s, ws))
        for words in PLAY:
            said = await ws.says(words)
            assert (said or len(words) == 1) and "4111" not in said and not ws.over and not line_.done(), (name, words, said)
            if hit:
                break
        assert await ws.says("How is Apple doing?") == "Okay", name
        line_.cancel()
        await asyncio.gather(line_, return_exceptions=True)
        await ws_mod.finish(s)
    with caplog.at_level(logging.INFO):
        asyncio.run(go())
    assert "4111" not in caplog.text


@pytest.mark.parametrize("name", ["silence_watch", "call_timer"])
def test_a_watcher_that_breaks_is_started_again(on, down, monkeypatch, name):  # noqa: F811
    monkeypatch.setattr(get_settings(), "silence_seconds", 0.5 if name == "silence_watch" else 0)
    monkeypatch.setattr(get_settings(), "max_call_seconds", 300 if name == "silence_watch" else 1)
    monkeypatch.setattr(session_mod, "speech_seconds", lambda t: 0)
    f, hit = getattr(CallSession, name), []

    async def broken(self):
        if not hit:
            hit.append(1)
            raise RuntimeError(SECRET)
        await f(self)
    monkeypatch.setattr(CallSession, name, broken)
    c = Call(on)
    said = heard(c)
    assert hit and ("still there" in said if name == "silence_watch" else said.endswith("<end>"))
    c.end()


def test_are_you_still_there_is_not_asked_over_an_open_question(on, down, monkeypatch):  # noqa: F811
    """If the waiting change can't be closed, a yes to "are you still there?" would have saved it."""
    c = Call(on)
    c.say("Alert me if Nvidia drops 5 percent")
    with down:
        session(c).silence_s, session(c).quiet_since = 0.2, 0
        assert heard(c) == line("still_here") and "?" not in line("still_here")
        session(c).silence_s = 100
    c.end()


def test_a_goodbye_that_breaks_still_hangs_up(on, monkeypatch):  # noqa: F811
    c = Call(on)
    monkeypatch.setattr(session(c), "_emit", lambda *a: 1 / 0)
    c.ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "Goodbye", "last": True}))
    assert c.ws.receive_json()["type"] == "end"
    c.end()


def test_a_message_that_cannot_be_sent_does_not_silence_the_rest(on):  # noqa: F811
    c = Call(on)
    session(c).out.put_nowait((None, {"type": "text", "token": object(), "last": True}))
    assert say(c, "How is Apple doing?") == "Okay"
    c.end()


def test_trouble_in_the_practice_ends_the_play(on, monkeypatch):  # noqa: F811
    """After a real "sorry", the next question is a question, not an answer to the scammer."""
    c = Call(on)
    monkeypatch.setattr(session(c), "_play_scammer", lambda *a, **k: 1 / 0)
    assert line("trouble") in (say(c, "Practice a scam call"), heard(c) if c.sid else "")
    assert say(c, "How is Apple doing?") == "Okay"
    c.end()


def test_things_the_caller_did_not_say_are_not_apologized_for(on, monkeypatch):  # noqa: F811
    c = Call(on)
    s = session(c)
    for name in ("on_partial", "on_interrupt", "on_info", "on_error"):
        monkeypatch.setattr(s, name, lambda *a: 1 / 0)
    for m in ({"type": "prompt", "voicePrompt": "How is", "last": False}, {"type": "interrupt", "utteranceUntilInterrupt": "x"},
              {"type": "info", "name": "agentSpeaking", "value": "on"}, {"type": "error", "description": "x"}):
        c.ws.send_text(json.dumps(m))
    assert say(c, "How is Apple doing?") == "Okay"
    c.end()


# ---------------- the log ----------------

def test_the_log_says_what_and_where_but_not_the_words():
    try:
        db._run(lambda c: c.execute("SELECT '" + SECRET))
    except sqlite3.Error as e:
        assert brief(e) == f"OperationalError at db.py:{e.__traceback__.tb_next.tb_lineno}"
    assert brief(ValueError(SECRET)) == "ValueError"


def test_a_reply_that_fails_does_not_log_what_was_said(on, app, caplog):  # noqa: F811
    class Breaks(FakeLLM):
        async def stream(self, *a, **k):
            raise ValueError(SECRET)
            yield
    app.state.llm = Breaks()
    c = Call(on)
    with caplog.at_level(logging.INFO):
        assert say(c, "What do you think of it?") in AGAIN
    assert "4111" not in caplog.text and "ValueError" in caplog.text
    c.end()
