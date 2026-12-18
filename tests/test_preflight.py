"""Preflight: checks the live setup before the first real call (written before the code)."""
from types import SimpleNamespace

from app.preflight import run_checks

BASE = "https://stocklens-voice-production.up.railway.app"
NUMBER = "+12025550100"
OWNER = "+12025550123"
SID = "AC" + "a" * 32


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body if body is not None else {"db": True}

    def json(self):
        return self._body


def fake_get(status=200, body=None, raises=None):
    def get(url, timeout=10):
        assert url == f"{BASE}/readyz"
        if raises:
            raise raises
        return FakeResponse(status, body)
    return get


def number(voice_url=f"{BASE}/voice/incoming", method="POST", voice=True, phone=NUMBER):
    return SimpleNamespace(phone_number=phone, voice_url=voice_url, voice_method=method,
                           capabilities={"voice": voice, "sms": True})


def fake_client(numbers=None, balance="12.50", list_raises=None, balance_raises=None):
    def list_numbers(phone_number=None, limit=20):
        if list_raises:
            raise list_raises
        return [n for n in (numbers if numbers is not None else [number()]) if n.phone_number == phone_number]

    def fetch():
        if balance_raises:
            raise balance_raises
        return SimpleNamespace(balance=balance, currency="USD")

    return SimpleNamespace(
        incoming_phone_numbers=SimpleNamespace(list=list_numbers),
        api=SimpleNamespace(v2010=SimpleNamespace(account=SimpleNamespace(balance=SimpleNamespace(fetch=fetch)))))


def run(**kw):
    args = dict(base_url=BASE, twilio_number=NUMBER, owner_phone=OWNER, client=fake_client(), get=fake_get())
    args.update(kw)
    return {c.name: c for c in run_checks(**args)}


def failing(checks):
    return sorted(n for n, c in checks.items() if c.status == "fail")


# ---------- the happy path ----------

def test_everything_configured_passes():
    checks = run()
    assert failing(checks) == []
    assert {"server", "number_owned", "voice_capable", "webhook_url", "webhook_method", "not_personal_number",
            "balance"} <= set(checks)
    manual = [c for c in checks.values() if c.status == "manual"]
    assert {c.name for c in manual} == {"ai_addendum", "geo_permissions"}   # no API for these


def test_trailing_slash_in_base_url_is_fine():
    assert failing(run(base_url=BASE + "/")) == []


# ---------- each mistake is caught, with a fix in the message ----------

def test_server_down_or_db_not_ready():
    assert failing(run(get=fake_get(status=503))) == ["server"]
    assert failing(run(get=fake_get(body={"db": False}))) == ["server"]
    assert failing(run(get=fake_get(raises=ConnectionError("refused")))) == ["server"]


def test_number_not_in_this_account():
    checks = run(client=fake_client(numbers=[]))
    assert "number_owned" in failing(checks)
    # checks that need the number say why they couldn't run, instead of passing
    for name in ("voice_capable", "webhook_url", "webhook_method"):
        assert checks[name].status == "fail" and "number" in checks[name].detail.lower()


def test_number_without_voice():
    assert failing(run(client=fake_client(numbers=[number(voice=False)]))) == ["voice_capable"]


def test_webhook_points_somewhere_else():
    checks = run(client=fake_client(numbers=[number(voice_url="https://demo.twilio.com/welcome/voice/")]))
    assert failing(checks) == ["webhook_url"]
    assert f"{BASE}/voice/incoming" in checks["webhook_url"].detail          # tells you what to paste


def test_webhook_missing_or_with_trailing_slash():
    assert failing(run(client=fake_client(numbers=[number(voice_url="")]))) == ["webhook_url"]
    assert failing(run(client=fake_client(numbers=[number(voice_url=f"{BASE}/voice/incoming/")]))) == ["webhook_url"]


def test_webhook_uses_get():
    assert failing(run(client=fake_client(numbers=[number(method="GET")]))) == ["webhook_method"]


def test_twilio_number_still_the_personal_placeholder():
    checks = run(twilio_number=OWNER, client=fake_client(numbers=[number(phone=OWNER)]))
    assert "not_personal_number" in failing(checks)


def test_low_balance_is_flagged():
    checks = run(client=fake_client(balance="3.10"))
    assert failing(checks) == ["balance"] and "3.10" in checks["balance"].detail


def test_twilio_errors_become_failures_without_leaking_secrets():
    boom = Exception("HTTP 401 Unauthorized: authenticate with token sk_should_not_matter")
    checks = run(client=fake_client(list_raises=boom, balance_raises=boom))
    assert "number_owned" in failing(checks) and "balance" in failing(checks)
    assert all("sk_should_not_matter" not in c.detail for c in checks.values())


# ---------- report and exit code (also written before the code) ----------

def test_report_marks_each_check_and_exit_code_follows_failures():
    from app.preflight import report
    text, code = report(list(run().values()))
    assert code == 0 and "FAIL" not in text and text.count("MANUAL") == 2 and "PASS" in text
    text, code = report(list(run(client=fake_client(numbers=[number(method="GET")])).values()))
    assert code == 1 and "FAIL  webhook_method" in text and "set it to HTTP POST" in text
