"""H: a guest can get real alert calls on their own phone, after proving it is theirs with a
Twilio Verify code. The rules that keep this from calling strangers are the point of the file."""
import asyncio
import json
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app import db
from app.config import get_settings
from app.voice.outbound import OutboundError, place_call
from app.worker.alert_watcher import USERS_ON_LINE, check_once, quiet_for_phone
from tests.conftest import ACCOUNT, hang_up, post_signed, sign

GUEST = "+12125550187"
OWNER = "+12025550123"
CODE = "482913"
NOON_NY = datetime(2026, 12, 23, 17, 0, tzinfo=timezone.utc).timestamp()


class FakeVerify:
    """client.verify.v2.services(sid).verifications / .verification_checks"""

    def __init__(self):
        self.sent, self.fail = [], False
        me = self

        class Sends:
            def create(self, to, channel):
                if me.fail:
                    raise RuntimeError("sms down")
                me.sent.append((to, channel))

        class Checks:
            def create(self, to, code):
                return SimpleNamespace(status="approved" if code == CODE else "pending")
        svc = SimpleNamespace(verifications=Sends(), verification_checks=Checks())
        self.v2 = SimpleNamespace(services=lambda sid: svc)


class Model:
    async def stream(self, system, history, run_tool=None):
        t = history[-1].text.lower()
        if "alert me" in t:
            r = await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
        elif "call my phone" in t:
            r = await run_tool("propose_phone_alerts", {})
        elif "demo" in t:
            r = await run_tool("propose_run_demo", {"symbol": "NVDA"})
        elif "sure text it" in t:
            r = await run_tool("confirm_pending", {})
        else:
            r = {"summary": "Okay"}
        yield r.get("summary") or (r["error"] + " " + r.get("message", "") if "error" in r else r["status"])


@pytest.fixture
def on(client, app, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "twilio_verify_service_sid", "VA" + "3" * 32)
    app.state.twilio.verify = FakeVerify()
    app.state.llm = Model()

    def q(c):
        for t in ("rate_events", "verified_phones", "opt_outs", "market_overrides", "resume_points"):
            c.execute(f"DELETE FROM {t}")
        c.execute("UPDATE alerts SET status='deleted'")
    asyncio.run(db.run(q))
    yield client
    for c in list(OPEN):          # a failed test must not leave a socket open: the suite would hang
        c.end()
    asyncio.run(db.run(q))


def reply(ws):
    out = ""
    while True:
        m = ws.receive_json()
        out += m.get("token", "")
        if m.get("last"):
            return out


OPEN: list = []


class Call:
    def __init__(self, client, frm=GUEST, sid=None, dial=True, **form):
        self.sid = sid or "CA" + uuid.uuid4().hex
        if dial:
            post_signed(client, "/voice/incoming", {"CallSid": self.sid, "AccountSid": ACCOUNT, "From": frm, **form})
        self.ctx = client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})})
        self.ws = self.ctx.__enter__()
        OPEN.append(self)
        self.ws.send_text(json.dumps({"type": "setup", "callSid": self.sid, "accountSid": ACCOUNT, "from": frm}))

    def say(self, text):
        self.ws.send_text(json.dumps({"type": "prompt", "voicePrompt": text, "last": True}))
        return reply(self.ws)

    def keys(self, digits):
        for d in digits:
            self.ws.send_text(json.dumps({"type": "dtmf", "digit": d}))
        return reply(self.ws)

    def end(self):
        hang_up(self.ws, lambda: asyncio.run(db.get_call(self.sid))["ended_at"] is not None)
        self.ctx.__exit__(None, None, None)
        OPEN.remove(self)


def verify(client, **kw):
    c = Call(client, **kw)
    c.say("Alert me if Nvidia drops 5 percent")
    c.say("Yes")
    c.say("Call my phone")
    c.say("Yes")
    said = c.keys(CODE)
    return c, said


def phones():
    return asyncio.run(db.run(lambda c: [dict(r) for r in c.execute("SELECT * FROM verified_phones")]))


def crash(app, now=NOON_NY, force=False):
    asyncio.run(db.set_override("NVDA", -6.2, 30))
    return asyncio.run(check_once(app.state.twilio, force=force, now=now))


# ---------- becoming verified ----------

def test_the_whole_path_from_guest_to_a_real_call(on, app):
    c = Call(on)
    c.say("Alert me if Nvidia drops 5 percent")
    assert "say: call my phone" in c.say("Yes")                       # the way to a real call is offered
    a = c.say("Call my phone")
    assert "automated alert calls" in a and "7 days" in a             # what they agree to
    assert app.state.twilio.verify.sent == []                          # nothing sent before the yes
    a = c.say("Yes")
    assert app.state.twilio.verify.sent == [(GUEST, "sms")]
    assert "enter it on your keypad" in a.lower() and "agree" in a
    a = c.keys(CODE)
    assert a.startswith("Your phone is verified") and CODE not in a
    c.end()
    crash(app)
    (dialed,) = app.state.twilio.calls.created
    assert dialed["to"] == GUEST
    job = dialed["url"].split("job=")[1]
    sid = "CA" + uuid.uuid4().hex
    twiml = post_signed(on, "/voice/outbound-answer", {"CallSid": sid, "AccountSid": ACCOUNT, "AnsweredBy": "human"}, f"job={job}").text
    assert "Nvidia is down 6.2 percent" in twiml and "Press 9 to stop these calls" in twiml
    assert asyncio.run(db.get_call(sid))["mode"] == "guest_alert"


def test_wrong_codes_close_entry_and_verify_nothing(on):
    c = Call(on)
    c.say("Call my phone")
    c.say("Yes")
    assert "didn't match" in c.keys("111111")
    assert "didn't match" in c.keys("222222")
    assert "can't check any more codes" in c.keys("333333")
    c.end()
    assert phones() == []


def test_the_model_can_not_send_a_code_on_its_own(on, app):
    c = Call(on)
    c.say("Call my phone")
    c.say("sure text it to me now okay friend")                       # not a clear yes; the model tries anyway
    assert app.state.twilio.verify.sent == []
    c.end()


def test_a_code_can_be_spoken(on):
    c = Call(on)
    c.say("Call my phone")
    c.say("Yes")
    assert c.say("It's 4 8 2 9 1 3").startswith("Your phone is verified")
    c.end()


def test_keys_answer_an_open_question_before_they_count_as_a_code(on):
    c = Call(on)
    c.say("Call my phone")
    c.say("Yes")
    c.say("Alert me if Nvidia drops 5 percent")
    assert c.keys("1").startswith("Done")
    assert c.keys(CODE).startswith("Your phone is verified")
    c.end()


# ---------- who can not ----------

def test_off_web_hidden_and_foreign_callers_can_not(on, app, monkeypatch):
    for frm, why in (("client:web-1", "real phone"), ("anonymous", "real phone"), ("+266696687", "real phone"),
                     ("+447400123456", "country")):
        c = Call(on, frm=frm)
        assert why in c.say("Call my phone"), frm
        c.end()
    monkeypatch.setattr(get_settings(), "twilio_verify_service_sid", "")
    c = Call(on)
    assert "notavailable" in c.say("Call my phone")
    c.end()
    assert app.state.twilio.verify.sent == []


def a_minute_later():
    """One text a minute per phone: let that minute pass."""
    asyncio.run(db.run(lambda c: c.execute("UPDATE rate_events SET created_at = created_at - 61")))


def test_codes_are_limited_per_number_and_a_failed_sms_is_admitted(on, app):
    for _ in range(3):
        c = Call(on)
        c.say("Call my phone")
        c.say("Yes")
        c.end()
        a_minute_later()
    c = Call(on)
    c.say("Call my phone")
    assert "too many codes" in c.say("Yes")
    c.end()
    assert len(app.state.twilio.verify.sent) == 3
    app.state.twilio.verify.fail = True
    c = Call(on, frm="+12125550188")
    c.say("Call my phone")
    assert "couldn't send" in c.say("Yes")
    c.end()


def test_a_verified_guest_is_not_the_owner(on):
    c, _ = verify(on)
    assert c.say("Run the demo").startswith("owneronly")
    c.end()
    c = Call(on)                                                       # caller ID alone restores nothing
    assert "say: call my phone" in (c.say("Alert me if Nvidia drops 5 percent") and c.say("Yes"))
    c.end()


# ---------- calling them ----------

def test_no_one_unverified_is_ever_dialed(on, app):
    c = Call(on)
    c.say("Alert me if Nvidia drops 5 percent")
    c.say("Yes")
    c.end()
    crash(app)
    assert app.state.twilio.calls.created == []
    with pytest.raises(OutboundError):
        asyncio.run(place_call(app.state.twilio, GUEST, "alert"))


def test_not_at_night_where_they_live_even_when_forced(on, app):
    c, _ = verify(on)
    c.end()
    assert quiet_for_phone(GUEST, NOON_NY) is False
    night = datetime(2026, 12, 23, 8, 0, tzinfo=timezone.utc).timestamp()      # 3 AM in New York
    assert quiet_for_phone(GUEST, night) is True
    assert quiet_for_phone("+821055551234", NOON_NY) is True                    # 2 AM in Seoul
    crash(app, now=night, force=True)
    assert app.state.twilio.calls.created == []


def test_not_while_they_are_on_the_line_with_us(on, app):
    c, _ = verify(on)
    crash(app)
    assert app.state.twilio.calls.created == [] and USERS_ON_LINE
    c.end()
    assert not USERS_ON_LINE
    crash(app)
    assert len(app.state.twilio.calls.created) == 1


def test_daily_limits_per_guest_and_for_all_guests(on, app, monkeypatch):
    s = get_settings()
    c, _ = verify(on)
    c.end()

    def again():
        asyncio.run(db.run(lambda x: x.execute("UPDATE alerts SET status='armed', attempts=0, next_attempt_at=NULL "
                                               "WHERE status IN ('calling','triggered','armed')")))
        crash(app)
        return len(app.state.twilio.calls.created)
    assert [again() for _ in range(4)] == [1, 2, 2, 2]                          # two a day
    asyncio.run(db.run(lambda x: x.execute("DELETE FROM rate_events")))
    monkeypatch.setattr(s, "guest_outbound_per_day", 0)
    assert again() == 2


def test_guest_calls_do_not_use_up_the_owners_budget(on, app):
    c, _ = verify(on)
    c.end()
    crash(app)
    assert asyncio.run(db.rate_count("outbound:global", 86400)) == 0


# ---------- stopping, and forgetting ----------

def test_pressing_nine_on_the_call_stops_everything(on, app):
    c, _ = verify(on)
    c.end()
    crash(app)
    job = app.state.twilio.calls.created[0]["url"].split("job=")[1]
    sid = "CA" + uuid.uuid4().hex
    post_signed(on, "/voice/outbound-answer", {"CallSid": sid, "AccountSid": ACCOUNT, "AnsweredBy": "human"}, f"job={job}")
    c = Call(on, frm=get_settings().twilio_number, sid=sid, dial=False)
    assert "won't call you again" in c.keys("9")
    c.end()
    assert phones() == []
    asyncio.run(db.run(lambda x: x.execute("UPDATE alerts SET status='armed' WHERE status!='deleted'")))
    crash(app)
    assert len(app.state.twilio.calls.created) == 1
    c = Call(on)                                                       # and no new codes for that number
    assert "optedout" in c.say("Call my phone")
    c.end()


def test_stop_calling_me_works_on_any_call(on):
    c, _ = verify(on)
    c.end()
    c = Call(on, StirVerstat="TN-Validation-Passed-A")       # the network vouches for the number: remembered
    assert "won't call you again" in c.say("Please stop calling me")
    c.end()
    assert phones() == []
    rows = asyncio.run(db.run(lambda x: [dict(r) for r in x.execute("SELECT * FROM opt_outs")]))
    assert len(rows) == 1 and "5550187" not in json.dumps(rows)


def test_the_number_is_deleted_when_it_expires(on, app):
    c, _ = verify(on)
    c.end()
    crash(app)
    later = NOON_NY + 8 * 86400
    asyncio.run(db.run(lambda x: x.execute("UPDATE verified_phones SET expires_at=?", (NOON_NY + 1,))))
    crash(app, now=later)
    assert phones() == [] and len(app.state.twilio.calls.created) == 1

    def everything(c):
        names = [r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return json.dumps([[list(r) for r in c.execute(f"SELECT * FROM {n}")] for n in names], default=str)
    assert "2125550187" not in asyncio.run(db.run(everything))         # jobs and calls hold no trace either


def test_verifying_again_moves_the_alerts_to_the_new_call(on, app):
    c, _ = verify(on)
    c.end()
    a_minute_later()
    c = Call(on)
    c.say("Call my phone")
    c.say("Yes")
    assert "1 alert" in c.keys(CODE)
    c.end()
    assert len(phones()) == 1
    crash(app)
    assert len(app.state.twilio.calls.created) == 1


def test_voicemail_hears_nothing_private(on, app):
    c, _ = verify(on)
    c.end()
    crash(app)
    job = app.state.twilio.calls.created[0]["url"].split("job=")[1]
    t = post_signed(on, "/voice/outbound-answer", {"CallSid": "CAvm" + uuid.uuid4().hex, "AccountSid": ACCOUNT,
                                                   "AnsweredBy": "machine_start"}, f"job={job}").text
    assert "Nvidia" not in t


def test_codes_never_reach_the_log_the_timeline_or_the_model(on, caplog):
    seen = []

    class Spy(Model):
        async def stream(self, system, history, run_tool=None):
            seen.append(system + json.dumps([h.text for h in history]))
            async for x in super().stream(system, history, run_tool):
                yield x
    on.app.state.llm = Spy()
    c = Call(on)
    c.say("Call my phone")
    c.say("Yes")
    c.say("482913")
    c.say("Hello")
    c.end()
    events = json.dumps(asyncio.run(db.call_events(c.sid)))
    log = " ".join(str(getattr(r, "fields", "")) + r.getMessage() for r in caplog.records)
    assert CODE not in events and CODE not in log and all(CODE not in x for x in seen) and GUEST not in log


# ---------- saying what is true for this caller ----------

def test_with_guest_calls_on_nobody_is_told_only_the_owner_gets_calls(on):
    c = Call(on)
    a = c.say("Alert me if Nvidia drops 5 percent")
    assert a == "Save an alert for when Nvidia falls 5 percent or more in a day"
    assert c.say("Yes") == ("Done, saved for when Nvidia falls 5 percent or more in a day. "
                            "To get a real call when it happens, say: call my phone.")
    c.end()


def test_a_browser_or_hidden_caller_is_told_how_to_get_calls(on):
    c = Call(on, frm="client:web-9")
    assert "owner" not in c.say("Alert me if Nvidia drops 5 percent")
    a = c.say("Yes")
    assert "owner" not in a and "call the demo number from your phone" in a
    c.end()


def test_a_phone_that_opted_out_is_told_so(on):
    c = Call(on)
    c.say("Stop calling me")
    c.say("Alert me if Nvidia drops 5 percent")
    assert "asked not to be called" in c.say("Yes")
    c.end()


def test_with_guest_calls_off_the_owner_only_note_stays(on, monkeypatch):
    monkeypatch.setattr(get_settings(), "twilio_verify_service_sid", "")
    c = Call(on)
    assert "only go to the owner's phone" in c.say("Alert me if Nvidia drops 5 percent")
    assert "only the owner's phone" in c.say("Yes")
    c.end()
