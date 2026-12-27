"""Second security pass (2026-12-25): attacks on the fixes themselves. Written, and seen failing,
before the code."""
import asyncio
import json
import time
import uuid

import pytest

from app import db
from app.config import get_settings
from app.privacy import PhoneNumber
from tests.conftest import ACCOUNT, hang_up, post_signed, sign
from tests.test_security_hardening import JUDGE, on, ring, wipe  # noqa: F401
from tests.test_verified_guests import Call, phones
from tests.test_web_call import web  # noqa: F401


# ---------- the judges' door ----------

def test_one_phone_cannot_use_up_the_judges_door(on, monkeypatch):  # noqa: F811
    s = get_settings()
    monkeypatch.setattr(s, "inbound_per_caller_per_day", 0)
    monkeypatch.setattr(s, "judge_gate_per_day", 20)
    offered = sum("<Gather" in ring(on, "+12125550181").text for _ in range(40))
    assert offered == 5
    assert "<Gather" in ring(on, "+12125550182").text                      # the next caller still gets it


def test_code_guessing_stays_hopeless_even_with_many_phones():
    """Upper bound: every daily call and every door prompt spent on wrong codes, for the two weeks
    the judging lasts."""
    from app import judges
    s = get_settings()
    phones_at_door = s.judge_gate_per_day / 5
    guesses = (s.inbound_global_per_day / s.inbound_per_caller_per_day + phones_at_door) * judges.FAILS_PER_PHONE_PER_DAY
    assert guesses * 14 / 1_000_000 < 0.01


# ---------- the talk-time ceiling ----------

def test_quick_hang_ups_do_not_eat_the_days_talk_time(on):  # noqa: F811
    now = time.time()
    for _ in range(100):                                                    # rang, never connected
        asyncio.run(db.run(lambda c: c.execute(
            "INSERT INTO calls (call_sid, direction, mode, created_at) VALUES (?, 'inbound', 'inbound', ?)",
            ("CA" + uuid.uuid4().hex, now - 4000))))
    assert asyncio.run(db.inbound_seconds(now, 300)) <= 100 * 60
    assert "ConversationRelay" in ring(on, "+12125550183").text


# ---------- a web page can add its own fields to a browser call's webhook ----------

def test_a_browser_call_cannot_claim_to_be_a_phone(on, app):  # noqa: F811
    """Fields a page passes to device.connect() reach us inside a request that Twilio signs."""
    sid = "CA" + uuid.uuid4().hex
    victim = "+12125550184"
    r = ring(on, victim, sid, ApplicationSid="AP" + "2" * 32, StirVerstat="TN-Validation-Passed-A")
    assert r.status_code == 200
    row = asyncio.run(db.get_call(sid))
    assert row["attested"] == 0 and row["caller_key"] is None
    c = Call(on, frm=victim, sid=sid, dial=False)
    assert "nonumber" in c.say("Call my phone")
    c.say("Stop calling me")
    c.end()
    assert app.state.twilio.verify.sent == [] and phones() == []
    assert not asyncio.run(db.opted_out(PhoneNumber(victim).opt_keys, 0))


def test_a_browser_cannot_vouch_for_itself(on):  # noqa: F811
    sid = "CA" + uuid.uuid4().hex
    ring(on, "client:web-1", sid, StirVerstat="TN-Validation-Passed-A")
    assert asyncio.run(db.get_call(sid))["attested"] == 0


@pytest.mark.parametrize("field", ["From", "CallSid", "AccountSid", "StirVerstat", "Digits"])
def test_a_field_sent_twice_is_refused(client, field):
    from twilio.request_validator import RequestValidator
    from urllib.parse import urlencode
    from starlette.datastructures import FormData
    pairs = [("CallSid", "CA1"), ("AccountSid", ACCOUNT), ("From", "client:web-1"), ("StirVerstat", "x"), ("Digits", "1")]
    pairs.append((field, "+12025550123"))
    url = "https://example.test/voice/incoming"
    sig = RequestValidator(get_settings().twilio_auth_token).compute_signature(url, FormData(pairs))
    r = client.post("/voice/incoming", content=urlencode(pairs),
                    headers={"X-Twilio-Signature": sig, "Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 403


def test_other_websites_cannot_spend_our_browser_calls(web):  # noqa: F811
    for site in ("cross-site", "same-site"):
        assert web.post("/call/token", headers={"Sec-Fetch-Site": site, "X-Real-IP": "203.0.113.77"}).status_code == 403
    assert asyncio.run(db.run(lambda c: c.execute("SELECT COUNT(*) FROM rate_events").fetchone()[0])) == 0
    assert web.post("/call/token", headers={"Sec-Fetch-Site": "same-origin", "X-Real-IP": "203.0.113.77"}).status_code == 200


# ---------- very long input ----------

def test_a_huge_sentence_is_cut_before_it_reaches_the_model(client, app):
    seen = []

    class Grab:
        async def stream(self, system, history, run_tool=None):
            seen.append(len(history[-1].text))
            yield "Okay."
    wipe()
    app.state.llm = Grab()
    sid = "CA" + uuid.uuid4().hex
    ring(client, "+12125550185", sid)
    with client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})}) as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": sid, "accountSid": ACCOUNT, "from": "+12125550185"}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "tell me " * 7000, "last": True}))
        while not ws.receive_json().get("last"):
            pass
        hang_up(ws)
    assert seen and max(seen) <= 2000


@pytest.mark.parametrize("evil", ["so " * 700, "the my code is " * 130, "1 , . - " * 250, "please stop " * 160,
                                  "what is a" + " a" * 990, "$1,111" * 330, "hi hello hey " * 150, "+1" * 1000, "job=" * 500])
def test_no_pattern_can_be_made_slow(evil):
    from app.agent import confirm, glossary, router, speech
    from app.logutil import redact
    from app.voice import session
    t0 = time.perf_counter()
    for f in (glossary.asked_term, router.plan, router.find_symbols, speech.clean, redact, confirm.classify,
              session._SPOKEN_CODE.fullmatch, confirm._JUDGE.search, confirm._OPT_OUT.search, confirm._REPEAT.search):
        f(evil)
        f(evil + "!")
    assert time.perf_counter() - t0 < 0.5


def test_a_request_path_cannot_forge_a_log_line():
    from tests.test_security_hardening import line
    out = line("%s", 'GET /x"}\n{"level": "INFO", "msg": "fake"} HTTP/1.1')
    assert "\n" not in out and json.loads(out)["level"] == "WARNING"


# ---------- found by scripts/attack_local.py ----------

@pytest.mark.parametrize("junk", ["[]", "null", "7", '{"type": 5}', '{"type": "dtmf"}', '{"type": "dtmf", "digit": {"a": 1}}',
                                  '{"type": "prompt", "voicePrompt": 5}', '{"type": "prompt", "voicePrompt": null}',
                                  '{"type": "interrupt", "utteranceUntilInterrupt": 5}', '{"type": "info", "name": {}, "value": []}',
                                  '{"type": "info", "name": "agentSpeaking", "value": {}}', '{"type": "error", "description": []}'])
def test_a_malformed_message_does_not_end_the_call(on, junk):  # noqa: F811
    c = Call(on)
    c.ws.send_text(junk)
    if '"prompt"' in junk or '"digit"' in junk:
        time.sleep(0.1)
    assert c.say("Hello there")
    c.end()


@pytest.mark.parametrize("junk", ["[]", "null", "5", '"x"', '{"type": "setup", "callSid": {"a": 1}}', '{"type": "setup", "callSid": ["CA1"]}'])
def test_a_malformed_first_message_closes_quietly(client, junk):
    from starlette.websockets import WebSocketDisconnect
    with client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})}) as ws:
        ws.send_text(junk)
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
        assert e.value.code == 1008


def test_a_secret_put_in_an_address_by_mistake_is_not_logged():
    from tests.test_security_hardening import line
    for q in ("token=hush", "authorization=Bearer%20hush", "key=hush", "x=1&password=hush&y=2", "code=hush", "pin=hush"):
        assert "hush" not in line('"GET /admin/stats?%s HTTP/1.1" 401', q)


# ---------- many guesses at the same moment ----------

def test_guesses_sent_at_the_same_moment_are_all_counted(on):  # noqa: F811
    from app import judges
    me = PhoneNumber("+12125550186")

    async def burst():
        wrong = await asyncio.gather(*(judges.check_code(me, "111111") for _ in range(40)))
        return wrong.count("wrong"), await judges.check_code(me, JUDGE)
    assert asyncio.run(burst()) == (5, "locked")


def test_the_right_judge_code_does_not_use_up_a_try(on):  # noqa: F811
    from app import judges
    me = PhoneNumber("+12125550187")

    async def many():
        return {await judges.check_code(me, JUDGE) for _ in range(12)}
    assert asyncio.run(many()) == {"ok"}


def test_admin_guesses_in_parallel_stop_at_the_limit(client):
    from types import SimpleNamespace

    from fastapi import HTTPException

    from app.security import require_admin
    wipe()
    req = SimpleNamespace(headers={"x-real-ip": "203.0.113.50"}, client=None)

    async def one():
        try:
            await require_admin(req, "Bearer wrong")
        except HTTPException as e:
            return e.status_code

    async def burst():
        return await asyncio.gather(*(one() for _ in range(80)))
    codes = asyncio.run(burst())
    assert codes.count(401) == 20 and codes.count(429) == 60
    wipe()


def _pin_call(client, attested):
    return Call(client, frm="+12025550123", **({"StirVerstat": "TN-Validation-Passed-A"} if attested else {}))


def test_someone_faking_the_owners_number_cannot_lock_the_owner_out(on, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "owner_pin", "4826")
    for _ in range(3):
        c = _pin_call(on, attested=False)
        for _ in range(3):
            c.keys("0000")
        c.end()
    c = _pin_call(on, attested=False)
    assert "accepted" not in c.keys("4826")                 # the faked line is locked
    c.end()
    c = _pin_call(on, attested=True)
    assert "PIN accepted" in c.keys("4826")                 # the real phone is not
    c.end()


@pytest.mark.parametrize("signature", [None, "", "forged", sign("wss://example.test/other", {}), sign("https://example.test/ws", {})])
def test_the_conversation_socket_never_opens_without_twilios_signature(client, signature):
    """Even for a call that really exists. (Switching this check off once went unnoticed.)"""
    from starlette.websockets import WebSocketDisconnect
    wipe()
    sid = "CA" + uuid.uuid4().hex
    ring(client, "+12125550188", sid)
    headers = {} if signature is None else {"x-twilio-signature": signature}
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect("/ws", headers=headers) as ws:
            ws.send_text(json.dumps({"type": "setup", "callSid": sid, "accountSid": ACCOUNT}))
            ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "How is Nvidia?", "last": True}))
            ws.receive_json()
    assert e.value.code == 1008


# ---------- a crowd of faked numbers ----------

def test_a_crowd_of_faked_numbers_cannot_close_the_door_to_a_real_phone(on, monkeypatch):  # noqa: F811
    """Faking caller IDs is cheap; a number the phone network vouches for is not. They wait in
    separate lines, so the faked ones can't use up the others' places."""
    s = get_settings()
    monkeypatch.setattr(s, "inbound_global_per_day", 0)
    monkeypatch.setattr(s, "judge_gate_per_day", 10)
    for i in range(12):
        ring(on, f"+1212555{3000 + i}")
    assert "<Gather" not in ring(on, "+12125550189").text                       # their line is used up
    sid, vouched = "CA" + uuid.uuid4().hex, {"StirVerstat": "TN-Validation-Passed-A"}
    assert "<Gather" in ring(on, "+12125550189", sid, **vouched).text
    monkeypatch.setattr(s, "judge_inbound_per_day", 0)                          # and so are the judges' seats
    r = post_signed(on, "/voice/judge-gate", {"CallSid": sid, "AccountSid": ACCOUNT, "From": "+12125550189", "Digits": JUDGE, **vouched})
    assert "ConversationRelay" not in r.text


def test_known_holes_in_packages_are_looked_for_every_week():
    import re
    from tests.test_security_hardening import ROOT
    text = (ROOT / ".github/workflows/audit.yml").read_text()
    assert "schedule:" in text and "pip-audit" in text and "requirements.txt" in text and "secrets." not in text
    assert all(re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", u) for u in re.findall(r"uses: (\S+)", text))
    assert "contents: read" in text


# ---------- the text message ----------

def test_a_phone_gets_at_most_one_text_a_minute(on, app):  # noqa: F811
    me, sent = "+12125550191", app.state.twilio.verify.sent
    for _ in range(2):
        c = Call(on, frm=me)
        c.say("Call my phone")
        said = c.say("Yes")
        c.end()
    assert len(sent) == 1 and "wait a minute" in said
    c = Call(on, frm="+12125550192")                                            # another phone is not held up
    c.say("Call my phone")
    assert "six digit code" in c.say("Yes")
    c.end()
    asyncio.run(db.run(lambda x: x.execute("UPDATE rate_events SET created_at = created_at - 61")))
    c = Call(on, frm=me)
    c.say("Call my phone")
    assert "six digit code" in c.say("Yes") and len(sent) == 3
    c.end()


def test_waiting_does_not_use_up_a_daily_try_and_a_failed_text_does_not_start_the_wait(on, app):  # noqa: F811
    me, verify = "+12125550193", app.state.twilio.verify
    verify.fail = True
    c = Call(on, frm=me)
    c.say("Call my phone")
    assert "couldn't send" in c.say("Yes")
    verify.fail = False
    c.say("Call my phone")
    assert "six digit code" in c.say("Yes")                                     # no wait after a failure
    c.end()
    key = PhoneNumber(me).rate_key("verify")
    used = asyncio.run(db.rate_count(key, 86_400))
    c = Call(on, frm=me)
    c.say("Call my phone")
    assert "wait a minute" in c.say("Yes")
    c.end()
    assert asyncio.run(db.rate_count(key, 86_400)) == used


def test_the_setup_script_switches_on_the_dont_share_warning(tmp_path):
    """Runs the real script against a pretend curl, for a new Verify service and for an existing one."""
    import os
    import shutil
    import subprocess

    from tests.test_security_hardening import ROOT
    if not shutil.which("jq"):
        pytest.skip("needs jq")
    fake = tmp_path / "curl"
    fake.write_text('#!/bin/bash\necho "$*" >> "$CURL_LOG"\ncase "$*" in\n'
                    '*IncomingPhone*) echo \'{"incoming_phone_numbers":[{"sid":"PN1","voice_url":"https://stocklens-voice-production.up.railway.app/voice/incoming","voice_method":"POST"}]}\';;\n'
                    '*verify.twilio.com*) echo \'{"sid":"VA9","do_not_share_warning_enabled":true}\';;\n'
                    '*Countries*) echo \'{"name":"X","low_risk_numbers_enabled":true}\';;\n*) echo \'{"friendly_name":"t","status":"active"}\';;\nesac\n')
    fake.chmod(0o755)
    env_file, log = tmp_path / ".env", tmp_path / "log"
    env_file.write_text("TWILIO_ACCOUNT_SID=AC1\nTWILIO_AUTH_TOKEN=x\nTWILIO_NUMBER=+12025550100\n")
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "ENV_FILE": str(env_file), "CURL_LOG": str(log)}
    for url in ("verify.twilio.com/v2/Services ", "verify.twilio.com/v2/Services/VA9 "):
        log.write_text("")
        r = subprocess.run(["bash", str(ROOT / "twilio_setup.sh"), "--guest-alerts"], env=env, capture_output=True, text=True)
        line = next(x for x in log.read_text().splitlines() if "verify.twilio.com" in x)
        assert r.returncode == 0 and "DoNotShareWarningEnabled=true" in line and url in line + " ", r.stdout + r.stderr
        assert "warning" in r.stdout.lower()


def test_databases_and_update_files_never_get_committed():
    from tests.test_security_hardening import ROOT
    ignored = (ROOT / ".gitignore").read_text().split()
    assert {".env", "*.db", "*.sqlite", "*.sqlite3", "security-update*.sh", "*.patch"} <= set(ignored)


def test_one_phone_has_one_spelling():
    """Found by random attack (tests/test_fuzz_calls.py): other ways to write a number were counted
    as other phones, so each had its own share of the per-phone limits."""
    from app.privacy import PhoneNumber
    plain = PhoneNumber("+12125550187")
    for odd in ("+12125550187;ext=9", "+1212555018\u0967".replace("\u0967", "\u096d"), " +1 (212) 555-0187 ",
                "tel:+1-212-555-0187", "+12125550187 x44", "\uff0b12125550187"):
        got = PhoneNumber(odd)
        assert got.e164 == plain.e164 and got == plain and got.rate_key("k") == plain.rate_key("k"), ascii(odd)
    for other in ("client:web-1", "", "anonymous", "+266696687", "sip:someone@example.com"):
        assert PhoneNumber(other).e164 == other
