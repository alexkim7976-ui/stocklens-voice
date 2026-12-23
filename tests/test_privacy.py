"""F11: personal information is encapsulated (private fields), not passed around as bare strings.

PhoneNumber and CallerWords keep their value in a private (name-mangled) field:
- str(), repr(), f-strings and format() show only a masked form, so a log line, an error
  message or a debug print can never leak the real value by accident.
- json.dumps() refuses them, so they can't slip into a JSON log, response or job context.
- The real value comes out only through ONE explicit, greppable accessor (.e164 / .text),
  used at the few places that truly need it: dialing Twilio, the model, the consent check.
- The per-caller rate-limit key is a hash, so the rate_events table stores no phone numbers.
Written before the code."""
import asyncio
import json
import logging

import pytest

from app import db
from app.logutil import JsonFormatter, log_event
from app.privacy import CallerWords, PhoneNumber
from tests.conftest import ACCOUNT, post_signed

RAW = "+821055551234"


# ---------- PhoneNumber ----------

def test_a_phone_number_is_masked_everywhere_it_prints():
    p = PhoneNumber(RAW)
    for shown in (str(p), repr(p), f"{p}", "{}".format(p), f"{p:>20}"):
        assert RAW not in shown and RAW[2:-4] not in shown
        assert "1234" in shown                                   # enough to recognize, not to dial
    assert p.e164 == RAW                                         # the one explicit way out


def test_a_phone_number_refuses_json_and_hides_its_field():
    p = PhoneNumber(RAW)
    with pytest.raises(TypeError):
        json.dumps({"to": p})
    with pytest.raises(AttributeError):
        p.__dict__                                               # __slots__: no open attribute bag
    assert not hasattr(p, "value") and not hasattr(p, "number") and not hasattr(p, "__value")


def test_phone_numbers_compare_in_constant_time_and_hash():
    p = PhoneNumber(RAW)
    assert p == RAW and RAW == p and p == PhoneNumber(RAW)
    assert p != PhoneNumber("+12025550123") and p != "+12025550123" and p != 1234
    assert hash(p) == hash(PhoneNumber(RAW))
    assert bool(p) and not PhoneNumber("") and not PhoneNumber(None)


def test_the_rate_key_is_a_hash_with_no_digits_of_the_number():
    a, b = PhoneNumber("+821011112222"), PhoneNumber("+821033332222")    # same last four digits
    ka, kb = a.rate_key("inbound:caller"), b.rate_key("inbound:caller")
    assert ka.startswith("inbound:caller:") and ka != kb
    assert ka == PhoneNumber("+821011112222").rate_key("inbound:caller")  # stable across calls
    assert "1111" not in ka and "2222" not in ka and "+" not in ka


# ---------- CallerWords ----------

def test_caller_words_show_a_count_never_the_content():
    w = CallerWords("my secret plan about Nvidia")
    for shown in (str(w), repr(w), f"{w}"):
        assert "secret" not in shown and "Nvidia" not in shown and "5" in shown
    assert w.text == "my secret plan about Nvidia" and w.words == 5
    assert bool(w) and not CallerWords("   ") and not CallerWords(None)
    with pytest.raises(TypeError):
        json.dumps({"heard": w})
    with pytest.raises(AttributeError):
        w.__dict__


# ---------- fail-safe logging ----------

def test_log_lines_mask_encapsulated_values_instead_of_crashing():
    logger = logging.getLogger("privacy-probe")
    record = {}

    class Grab(logging.Handler):
        def emit(self, r):
            record["line"] = JsonFormatter().format(r)
    h = Grab()
    logger.addHandler(h)
    logger.setLevel(logging.INFO)
    try:
        log_event(logger, "probe", to=PhoneNumber(RAW), heard=CallerWords("my secret plan"))
    finally:
        logger.removeHandler(h)
    line = record["line"]
    assert RAW not in line and "secret" not in line
    assert "1234" in line and json.loads(line)["msg"] == "probe"


# ---------- integration: the boundaries still get the real value ----------

def test_inbound_rate_keys_hold_no_phone_number(client):
    caller = "+12025559314"
    post_signed(client, "/voice/incoming", {"CallSid": "CApriv01", "AccountSid": ACCOUNT, "From": caller})

    def q(conn):
        return [r["key"] for r in conn.execute("SELECT key FROM rate_events WHERE key LIKE 'inbound:caller:%'")]
    keys = asyncio.run(db.run(q))
    assert keys and all(caller not in k and "9314" not in k for k in keys)


def test_inbound_limit_still_counts_per_caller(client, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "inbound_per_caller_per_day", 1)
    a = post_signed(client, "/voice/incoming", {"CallSid": "CApriv02", "AccountSid": ACCOUNT, "From": "+12025559601"})
    b = post_signed(client, "/voice/incoming", {"CallSid": "CApriv03", "AccountSid": ACCOUNT, "From": "+12025559601"})
    c = post_signed(client, "/voice/incoming", {"CallSid": "CApriv04", "AccountSid": ACCOUNT, "From": "+12025559602"})
    assert "ConversationRelay" in a.text and "daily demo limit" in b.text.lower()
    assert "ConversationRelay" in c.text                        # another caller is not blocked


def test_owner_is_still_recognized_through_the_encapsulated_compare(client, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "owner_pin", "4826")
    post_signed(client, "/voice/incoming", {"CallSid": "CApriv05", "AccountSid": ACCOUNT, "From": "+12025550123"})
    assert asyncio.run(db.get_call("CApriv05"))["mode"] == "owner_inbound"


def test_outbound_dials_the_real_number_and_shows_a_masked_one():
    from app.voice.outbound import callable_number
    num = callable_number("+12025550123")
    assert isinstance(num, PhoneNumber) and num.e164 == "+12025550123"
    assert "+12025550123" not in str(num)


def test_the_session_keeps_caller_words_encapsulated(client):
    from app.voice.session import CallSession
    from tests.conftest import FakeLLM

    class Sock:
        async def send_json(self, m):
            pass

    async def go():
        uid = await db.guest_user("CAprivwords")
        s = CallSession(Sock(), "CAprivwords", "inbound", FakeLLM(["Okay."]), user_id=uid)
        await s.on_prompt("my secret plan about Nvidia")
        await s.task
        await s.close()
        return s
    s = asyncio.run(go())
    assert isinstance(s.last_user_text, CallerWords)
    assert "secret" not in str(s.last_user_text) and "secret" not in repr(s.last_user_text)
    assert s.tool_ctx.current_text() == "my secret plan about Nvidia"   # the consent check needs the words


def test_migration_008_wipes_old_raw_number_rate_keys(client):
    def q(conn):
        names = {r["name"] for r in conn.execute("SELECT name FROM schema_version")}
        leftovers = conn.execute("SELECT COUNT(*) FROM rate_events WHERE key LIKE 'inbound:caller:+%'").fetchone()[0]
        return names, leftovers
    names, leftovers = asyncio.run(db.run(q))
    assert "008_privacy_cleanup.sql" in names and leftovers == 0


def test_the_rate_key_depends_on_a_server_secret(monkeypatch):
    """Phone numbers are few enough to try them all, and this repo is public: a fixed salt would
    let anyone with the database recover the numbers. The key must need a secret."""
    from app.config import get_settings
    a = PhoneNumber(RAW).rate_key("inbound:caller")
    monkeypatch.setattr(get_settings(), "admin_token", "b" * 32)
    assert PhoneNumber(RAW).rate_key("inbound:caller") != a
