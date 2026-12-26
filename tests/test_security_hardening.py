"""Fixes for the security review of 2026-12-25. Each test reproduces one finding; all of them were
written, and seen failing, before the code."""
import asyncio
import json
import logging
import re
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from twilio.base.exceptions import TwilioRestException

from app import db
from app.config import Settings, get_settings
from app.privacy import PhoneNumber
from app.voice.outbound import OutboundError, callable_number, place_call
from tests.conftest import ACCOUNT, post_signed
from tests.test_owner_pin import base_settings
from tests.test_resume import dial, talk
from tests.test_verified_guests import CODE, Call, FakeVerify, Model

ADMIN = {"Authorization": "Bearer " + "a" * 32}
JUDGE = "730146"
ROOT = Path(__file__).resolve().parent.parent


def wipe():
    def q(c):
        for t in ("rate_events", "verified_phones", "opt_outs", "resume_points", "user_events", "market_overrides"):
            c.execute(f"DELETE FROM {t}")
        c.execute("UPDATE alerts SET status='deleted'")
        c.execute("DELETE FROM call_events")
        c.execute("DELETE FROM calls")
    asyncio.run(db.run(q))


@pytest.fixture
def on(client, app, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "judge_code", JUDGE)
    monkeypatch.setattr(s, "twilio_verify_service_sid", "VA" + "3" * 32)
    app.state.twilio.verify = FakeVerify()
    app.state.llm = Model()
    wipe()
    yield client
    from tests.test_verified_guests import OPEN
    for c in list(OPEN):
        c.end()
    wipe()


def ring(client, frm, sid=None, **extra):
    return post_signed(client, "/voice/incoming",
                       {"CallSid": sid or "CA" + uuid.uuid4().hex, "AccountSid": ACCOUNT, "From": frm, **extra})


# ---------- 1. big requests ----------

class Probe:
    """The app behind the limit: records whether it was ever reached."""
    def __init__(self):
        self.bodies = []

    async def __call__(self, scope, receive, send):
        body = b""
        while True:
            m = await receive()
            body += m.get("body", b"")
            if not m.get("more_body"):
                break
        self.bodies.append(body)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


def through_limit(chunks, headers=(), delay=0.0, timeout=None):
    from app.limits import RequestGuard
    probe, sent, read = Probe(), [], []

    async def receive():
        if delay:
            await asyncio.sleep(delay)
        i = len(read)
        read.append(1)
        return {"type": "http.request", "body": chunks[i], "more_body": i + 1 < len(chunks)}

    async def send(m):
        sent.append(m)
    guard = RequestGuard(probe, max_body=1000, **({"body_timeout_s": timeout} if timeout else {}))
    asyncio.run(guard({"type": "http", "method": "POST", "path": "/x", "headers": list(headers)}, receive, send))
    return sent[0]["status"], probe.bodies, len(read)


def test_a_declared_big_body_is_refused_unread():
    status, seen, reads = through_limit([b"a" * 5000], [(b"content-length", b"5000")])
    assert (status, seen, reads) == (413, [], 0)


def test_an_undeclared_big_body_stops_at_the_limit():
    status, seen, reads = through_limit([b"a" * 400] * 100)
    assert status == 413 and seen == [] and reads <= 3


def test_a_body_that_trickles_in_is_cut_off():
    status, seen, _ = through_limit([b"a"] * 100, delay=0.03, timeout=0.1)
    assert status == 408 and seen == []


def test_a_normal_body_arrives_whole():
    status, seen, _ = through_limit([b"abc", b"def"], [(b"content-length", b"6")])
    assert (status, seen) == (200, [b"abcdef"])


def test_the_real_app_refuses_big_bodies_before_authentication(client):
    big = "x" * 200_000
    assert client.post("/admin/call", json={"to": big}).status_code == 413
    assert client.post("/voice/incoming", files={"f": big.encode()}).status_code == 413
    assert client.post("/voice/incoming", files={"f": b"small"}).status_code == 403       # was a 500


# ---------- 2. nobody can use up what the judges need ----------

def test_other_phones_cannot_use_up_the_judges_texts(on, app, monkeypatch):
    monkeypatch.setattr(get_settings(), "verify_codes_per_day", 0)                         # all used up by others
    c = Call(on)
    c.say("Judge demo")
    c.keys(JUDGE)
    assert "six digit code" in c.keys("1") and len(app.state.twilio.verify.sent) == 1
    c.end()


def test_other_peoples_wrong_codes_do_not_lock_a_judge_out(on):
    for i in range(300):
        asyncio.run(db.rate_record(PhoneNumber(f"+1212555{1000 + i}").rate_key("judge:fail")))
        asyncio.run(db.rate_record("judge:fail"))
    c = Call(on)
    c.say("Judge demo")
    assert "Thanks" in c.keys(JUDGE)
    c.end()


def test_one_phone_that_keeps_guessing_is_locked(on):
    me = PhoneNumber("+12125550187")
    for _ in range(5):
        asyncio.run(db.rate_record(me.rate_key("judge:fail")))
    c = Call(on)
    c.say("Judge demo")
    assert "can't check" in c.keys(JUDGE)
    c.end()


def gate(client, sid, digits, frm="+12125550187"):
    return post_signed(client, "/voice/judge-gate", {"CallSid": sid, "AccountSid": ACCOUNT, "From": frm, "Digits": digits})


@pytest.mark.parametrize("setting", ["inbound_global_per_day", "inbound_per_caller_per_day", "inbound_minutes_per_day"])
def test_when_the_demo_is_used_up_a_judge_still_gets_in(on, app, monkeypatch, setting):
    monkeypatch.setattr(get_settings(), setting, 0)
    sid = "CA" + uuid.uuid4().hex
    first = ring(on, "+12125550187", sid).text
    assert "<Gather" in first and "judge" in first and "ConversationRelay" not in first
    assert "ConversationRelay" not in gate(on, sid, "111111").text                         # a wrong code
    a = gate(on, sid, JUDGE).text
    assert "<ConversationRelay" in a and "Press 1" in a
    c = Call(on, sid=sid, dial=False)
    assert "six digit code" in c.keys("1")
    assert "Hang up now" in c.keys(CODE)
    assert not c.say("demo").startswith("Set a simulated")                                 # still not the owner
    c.end()


def test_without_a_judge_code_the_limit_message_is_as_before(on, monkeypatch):
    monkeypatch.setattr(get_settings(), "inbound_global_per_day", 0)
    monkeypatch.setattr(get_settings(), "judge_code", "")
    r = ring(on, "+12125550187").text
    assert "daily demo limit" in r and "<Gather" not in r
    assert "ConversationRelay" not in gate(on, "CAx", "").text


def test_the_judges_door_has_its_own_lock_and_needs_twilio(on, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "inbound_global_per_day", 0)
    assert on.post("/voice/judge-gate", data={"Digits": JUDGE}).status_code == 403          # no signature
    for _ in range(5):
        gate(on, "CAguess", "111111")
    assert "ConversationRelay" not in gate(on, "CAguess", JUDGE).text
    monkeypatch.setattr(s, "judge_inbound_per_day", 0)
    assert "ConversationRelay" not in gate(on, "CAother", JUDGE, "+12125550186").text
    monkeypatch.setattr(s, "judge_gate_per_day", 0)
    assert "<Gather" not in ring(on, "+12125550185").text


# ---------- 8. a day's talk time has a ceiling ----------

def test_talk_time_is_capped(on, monkeypatch):
    monkeypatch.setattr(get_settings(), "judge_code", "")
    monkeypatch.setattr(get_settings(), "inbound_minutes_per_day", 5)
    now = time.time()

    def add(minutes, ended=True):
        def q(c):
            c.execute("INSERT INTO calls (call_sid, direction, mode, created_at, ended_at) VALUES (?, 'inbound', 'inbound', ?, ?)",
                      ("CA" + uuid.uuid4().hex, now - minutes * 60, now if ended else None))
        asyncio.run(db.run(q))
    add(3)
    assert "ConversationRelay" in ring(on, "+12125550186").text
    add(3)
    assert "daily demo limit" in ring(on, "+12125550187").text


def test_a_call_that_never_closed_counts_as_a_minute(on):
    asyncio.run(db.run(lambda c: c.execute(
        "INSERT INTO calls (call_sid, direction, mode, created_at) VALUES ('CAopen', 'inbound', 'inbound', ?)",
        (time.time() - 50_000,))))
    assert asyncio.run(db.inbound_seconds(time.time(), 300)) == 60


# ---------- 3. only ordinary phones in the countries we chose ----------

@pytest.mark.parametrize("number, ok", [
    ("+12125550187", True), ("+14165550123", True), ("+821055551234", True),
    ("+18765551234", False), ("+18095551234", False), ("+17875551234", False),              # Jamaica, Dominican Rep., Puerto Rico
    ("+19002345678", False), ("+82607001234", False), ("+18005551234", False), ("+442071234567", False)])
def test_who_may_be_called(monkeypatch, number, ok):
    monkeypatch.setattr(get_settings(), "allowed_country_codes", "1,82")
    assert PhoneNumber(number).may_be_called({1, 82}) is ok
    if ok:
        assert callable_number(number, verified=True).e164 == number
    else:
        with pytest.raises(OutboundError):
            callable_number(number, verified=True)


def test_an_expensive_number_is_never_texted(on, app):
    c = Call(on, frm="+18765551234")
    assert "countrynotallowed" in c.say("Call my phone")
    c.end()
    assert app.state.twilio.verify.sent == []


# ---------- 4. "don't call me" survives a new admin token ----------

def test_opt_outs_survive_a_new_admin_token(on, monkeypatch):
    s, p = get_settings(), PhoneNumber("+12025553333")
    asyncio.run(db.opt_out(p.e164, p.rate_key("opt")))                                      # before PRIVACY_KEY existed
    monkeypatch.setattr(s, "privacy_key", "k" * 32)
    assert asyncio.run(db.opted_out(p.opt_keys, 0))                                         # adding the key keeps it
    q = PhoneNumber("+12025554444")
    asyncio.run(db.opt_out(q.e164, q.rate_key("opt")))
    monkeypatch.setattr(s, "admin_token", "b" * 40)
    assert asyncio.run(db.opted_out(q.opt_keys, 0))                                         # and rotating the token too


def test_the_privacy_key_must_be_long_and_is_only_reported_as_set(client, monkeypatch):
    with pytest.raises(ValueError):
        Settings(**base_settings(privacy_key="short"))
    monkeypatch.setattr(get_settings(), "privacy_key", "k" * 32)
    r = client.get("/admin/config", headers=ADMIN)
    assert r.json()["privacy_key_set"] is True and "k" * 32 not in r.text


# ---------- 5. no phone number in the log ----------

def line(msg, *args, exc_info=None):
    from app.logutil import JsonFormatter
    return JsonFormatter().format(logging.LogRecord("x", logging.WARNING, "f", 1, msg, args, exc_info))


def test_numbers_inside_other_peoples_messages_are_masked():
    said = line("outbound create rejected: %s", "The phone number +12025550123 is not valid; To=%2B821055551234")
    assert "2025550123" not in said and "821055551234" not in said and "0123" in said
    try:
        raise RuntimeError("can't call +12025550123")
    except RuntimeError as e:
        import sys
        assert "2025550123" not in line("boom", exc_info=sys.exc_info()) and e
    assert "1798169776.918" in line("t 1798169776.918") and "CA" + "1" * 32 in line("CA" + "1" * 32)


def test_a_refused_call_does_not_log_the_number(client, caplog):
    from app.logutil import JsonFormatter

    def boom(**k):
        raise TwilioRestException(400, "/Calls.json", msg=f"The phone number {k['to']} is not valid")
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM rate_events")))
    with pytest.raises(OutboundError):
        asyncio.run(place_call(SimpleNamespace(calls=SimpleNamespace(create=boom)), "+12025550123", "outbound_test"))
    assert caplog.records and not any("2025550123" in JsonFormatter().format(r) for r in caplog.records)


def test_the_access_log_is_ours_and_hides_job_tokens():
    from app.logutil import setup_logging
    root, saved = logging.getLogger(), logging.getLogger().handlers[:]
    try:
        setup_logging()
        for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
            assert logging.getLogger(name).handlers == [] and logging.getLogger(name).propagate
    finally:
        root.handlers[:] = saved
    assert "SECRET" not in line('%s - "%s %s"', "1.2.3.4", "POST", "/voice/status?job=SECRET-job_1&x=1")


# ---------- 7. people are told ----------

def test_the_greeting_says_it_is_an_ai(client):
    wipe()
    assert re.search(r"\bA ?I\b", ring(client, "+12125550186").text)


def test_the_privacy_page_says_who_hears_the_call(client):
    r = client.get("/privacy")
    assert r.status_code == 200 and "default-src 'none'" in r.headers["content-security-policy"]
    for fact in ("Twilio", "Google", "AI", "30 days", "7 days", "Press 9"):
        assert fact in r.text, fact
    assert "/privacy" in client.get("/call").text and "Google" in client.get("/call").text
    assert "/privacy" in client.get("/status").text


# ---------- 9. caller ID alone proves nothing ----------

def test_only_a_proven_caller_id_hears_what_was_talked_about(client):
    wipe()
    dial(client, "CAsec1")
    talk(client, "CAsec1", "How is Tesla?")
    for stir in (None, "TN-Validation-Passed-B", "TN-Validation-Failed-A", "No-TN-Validation"):
        extra = {"StirVerstat": stir} if stir else {}
        r = ring(client, "+12025550171", **extra).text
        assert "Welcome back" not in r and "Tesla" not in r.split("hints=")[0]
    assert "Tesla" in ring(client, "+12025550171", StirVerstat="TN-Validation-Passed-A").text


def test_a_spoofed_stop_ends_the_calls_but_does_not_lock_the_owner_of_the_phone_out(on, app):
    from tests.test_verified_guests import phones, verify
    c, _ = verify(on)
    c.end()
    c = Call(on)                                                   # same caller ID, nothing proven
    assert "won't call you again" in c.say("Stop calling me")
    c.end()
    assert phones() == []                                          # always safe to stop
    c = Call(on)
    assert "optedout" not in c.say("Call my phone")               # and the real person can start again
    c.end()


def test_a_proven_stop_is_remembered(on):
    from tests.test_verified_guests import verify
    c, _ = verify(on)
    c.say("Stop calling me")                                       # verified on this very call
    c.end()
    c = Call(on)
    assert "optedout" in c.say("Call my phone")
    c.end()


# ---------- 10. less powerful credentials for the API ----------

def test_the_api_key_is_used_instead_of_the_master_token(monkeypatch):
    from app.main import twilio_client
    s = get_settings()
    c = twilio_client(s)
    assert (c.username, c.password) == (s.twilio_account_sid, s.twilio_auth_token)
    monkeypatch.setattr(s, "twilio_api_key_sid", "SK" + "1" * 32)
    monkeypatch.setattr(s, "twilio_api_key_secret", "shh")
    c = twilio_client(s)
    assert (c.username, c.password, c.account_sid) == ("SK" + "1" * 32, "shh", s.twilio_account_sid)


# ---------- 11. old records go away ----------

def test_old_records_are_deleted_and_recent_ones_kept(client):
    wipe()
    now = time.time()
    old, new = now - 31 * 86_400, now - 3600

    def q(c):
        for i, t in (("old", old), ("new", new)):
            c.execute("INSERT INTO calls (call_sid, direction, mode, created_at, ended_at) VALUES (?, 'inbound', 'inbound', ?, ?)", (f"CA{i}", t, t))
            c.execute("INSERT INTO call_events (call_sid, t_ms, kind) VALUES (?, 1, 'connected')", (f"CA{i}",))
            uid = c.execute("INSERT INTO users (kind, guest_call, created_at) VALUES ('guest', ?, ?) RETURNING id", (f"CAkeep{i}", t)).fetchone()[0]
            c.execute("INSERT INTO alerts (user_id, symbol, direction, threshold_pct, created_at, updated_at) VALUES (?, 'NVDA', 'down', 5, ?, ?)", (uid, t, t))
            c.execute("INSERT INTO holdings (user_id, symbol, shares, created_at, updated_at) VALUES (?, 'NVDA', 1, ?, ?)", (uid, t, t))
            c.execute("INSERT INTO operations (id, user_id, call_sid, kind, payload, proposed_turn, created_at, expires_at) "
                      "VALUES (?, ?, ?, 'watch_add', '{}', 1, ?, ?)", (f"op{i}", uid, f"CA{i}", t, t))
            c.execute("INSERT INTO rate_events (key, created_at) VALUES (?, ?)", (f"ret:{i}", t))
            c.execute("INSERT INTO opt_outs (phone_key, created_at) VALUES (?, ?)", (f"opt:{i}", t))
            c.execute("INSERT OR REPLACE INTO outbound_jobs (token, to_number, state, created_at, updated_at) VALUES (?, '+1', 'completed', ?, ?)", (f"job{i}", t, t))
    asyncio.run(db.run(q))
    owner = asyncio.run(db.owner_user("+12025550123"))
    asyncio.run(db.purge_old(now, 30))

    def left(c):
        n = lambda sql: c.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "calls": [r[0] for r in c.execute("SELECT call_sid FROM calls")],
            "events": [r[0] for r in c.execute("SELECT call_sid FROM call_events")],
            "users": [r[0] for r in c.execute("SELECT guest_call FROM users WHERE guest_call LIKE 'CAkeep%'")],
            "ops": [r[0] for r in c.execute("SELECT id FROM operations WHERE id IN ('opold','opnew')")],
            "rates": [r[0] for r in c.execute("SELECT key FROM rate_events WHERE key LIKE 'ret:%'")],
            "opts": [r[0] for r in c.execute("SELECT phone_key FROM opt_outs")],
            "jobs": [r[0] for r in c.execute("SELECT token FROM outbound_jobs WHERE token IN ('jobold','jobnew')")],
            "owner": n(f"SELECT COUNT(*) FROM users WHERE id={owner}"),
            "orphans": n("SELECT COUNT(*) FROM alerts WHERE user_id NOT IN (SELECT id FROM users)")}
    assert asyncio.run(db.run(left)) == {
        "calls": ["CAnew"], "events": ["CAnew"], "users": ["CAkeepnew"], "ops": ["opnew"], "rates": ["ret:new"],
        "opts": ["opt:new"], "jobs": ["jobnew"], "owner": 1, "orphans": 0}


def test_the_newest_job_is_kept_so_job_order_never_restarts(client):
    def q(c):
        c.execute("DELETE FROM outbound_jobs")
        c.execute("INSERT INTO outbound_jobs (token, to_number, state, created_at, updated_at) VALUES ('ancient', '+1', 'completed', 1, 1)")
    asyncio.run(db.run(q))
    asyncio.run(db.purge_old(time.time(), 30))
    assert asyncio.run(db.job_state("ancient")) == "completed"


def test_a_verified_guest_is_never_purged_early(on):
    from tests.test_verified_guests import phones, verify
    c, _ = verify(on)
    c.end()
    asyncio.run(db.run(lambda x: x.execute("UPDATE users SET created_at=1 WHERE kind='guest'")))
    asyncio.run(db.purge_old(time.time(), 30))
    uid = phones()[0]["user_id"]
    assert len(asyncio.run(db.list_alerts(uid))) == 1


def test_stop_really_deletes_the_alerts(on):
    from tests.test_verified_guests import phones, verify
    c, _ = verify(on)
    uid = phones()[0]["user_id"]
    c.say("Stop calling me")
    c.end()
    assert asyncio.run(db.run(lambda x: x.execute("SELECT COUNT(*) FROM alerts WHERE user_id=?", (uid,)).fetchone()[0])) == 0


def test_the_watcher_purges_about_once_an_hour(client, app, monkeypatch):
    from app.worker import alert_watcher as w
    seen = []

    async def purge(now, days):
        seen.append(days)
    monkeypatch.setattr(db, "purge_old", purge)
    monkeypatch.setattr(w, "_last_purge", 0.0)
    now = time.time()
    for t in (now, now + 30, now + 3700):
        asyncio.run(w.check_once(app.state.twilio, now=t))
    assert seen == [30, 30]


# ---------- 12. headers and guessing the admin token ----------

def test_security_headers_are_on_every_page(client):
    for path in ("/", "/livez", "/status", "/call", "/admin/dashboard", "/nope"):
        h = client.get(path).headers
        assert "max-age=" in h["strict-transport-security"] and h["x-content-type-options"] == "nosniff", path


def test_guessing_the_admin_token_is_slowed_down(client):
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM rate_events")))
    ip = {"X-Real-IP": "203.0.113.9"}
    for _ in range(30):
        assert client.get("/admin/stats", headers=ip).status_code == 401                    # no token is not a guess
    codes = [client.get("/admin/stats", headers={**ip, "Authorization": "Bearer wrong"}).status_code for _ in range(22)]
    assert codes[:20] == [401] * 20 and codes[20:] == [429] * 2
    assert client.get("/admin/stats", headers={**ip, **ADMIN}).status_code == 429
    assert client.get("/admin/stats", headers={"X-Real-IP": "203.0.113.10", **ADMIN}).status_code == 200
    asyncio.run(db.run(lambda c: c.execute("DELETE FROM rate_events")))


def test_one_ipv6_network_is_one_visitor():
    from app.security import visitor_key
    req = lambda ip: SimpleNamespace(headers={"x-real-ip": ip}, client=None)  # noqa: E731
    a = visitor_key(req("2001:db8:1:2::1"), "p")
    assert a == visitor_key(req("2001:db8:1:2:ffff::9"), "p") != visitor_key(req("2001:db8:1:3::1"), "p")
    assert visitor_key(req("203.0.113.5"), "p") != visitor_key(req("203.0.113.6"), "p")
    assert visitor_key(req("not an ip"), "p").startswith("p:")


# ---------- 6 and 13. the build ----------

def test_workflow_actions_are_pinned_and_the_token_reaches_only_the_live_steps():
    live = (ROOT / ".github/workflows/live.yml").read_text()
    both = live + (ROOT / ".github/workflows/tests.yml").read_text()
    uses = re.findall(r"uses: (\S+)", both)
    assert uses and all(re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", u) for u in uses)
    assert "upload-artifact" not in live                                                   # a public repository's artifacts are public
    before_install, after = live.split("pip install")
    assert "secrets.TWILIO_AUTH_TOKEN" not in before_install.split("steps:")[0]
    for step in re.split(r"\n      - ", live)[1:]:
        if "secrets.TWILIO_AUTH_TOKEN" in step:
            assert "pip install" not in step and "uses:" not in step
    assert "secrets.TWILIO_AUTH_TOKEN" in after


@pytest.mark.parametrize("name", ["requirements.txt", "requirements-dev.txt"])
def test_every_package_is_pinned_with_a_hash(name):
    text = (ROOT / name).read_text()
    pins = re.findall(r"^([a-z0-9][\w.\[\]-]*)==\S+(.*)$", text, re.M | re.I)
    assert len(pins) > 15 and text.count("--hash=sha256:") >= len(pins)
    assert not re.search(r"^[a-z][\w.-]*\s*(>=|~=|$)", text, re.M | re.I)


def test_no_real_looking_phone_number_is_in_the_tests():
    """Only numbers set aside for fiction, Twilio's own test numbers, and the public demo number."""
    bad = set()
    for p in [*ROOT.glob("tests/*.py"), *ROOT.glob("scripts/*.py")]:
        for n in re.findall(r"\+1\d{10}", p.read_text()):
            if "555" not in (n[2:5], n[5:8]) and n not in ("+15187494251", "+15005550006", "+15005550009", "+19002345678"):
                bad.add(f"{p.name}: …{n[-4:]}")
    assert not bad


def test_json_has_no_phone_after_masking():
    assert json.loads(line("ok"))["msg"] == "ok"
