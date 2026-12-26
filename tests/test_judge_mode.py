"""J4: a one-minute tour for hackathon judges. With the judge code, the caller verifies their phone
as usual and the alert call comes seconds after they hang up. The code never weakens the rule that
only a phone whose owner typed a texted code is ever called. Written before the code."""
import asyncio
import json
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from app import db
from app.config import get_settings
from app.privacy import PhoneNumber
from app.worker.alert_watcher import check_once
from tests.test_owner_pin import base_settings
from tests.test_verified_guests import CODE, Call, FakeVerify, Model

JUDGE = "730146"
ME = "+12125550187"
NIGHT = datetime(2026, 12, 23, 8, 0, tzinfo=timezone.utc).timestamp()       # 3 AM in New York


@pytest.fixture
def on(client, app, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "judge_code", JUDGE)
    monkeypatch.setattr(s, "twilio_verify_service_sid", "VA" + "3" * 32)
    app.state.twilio.verify = FakeVerify()
    app.state.llm = Model()

    def q(c):
        for t in ("rate_events", "verified_phones", "opt_outs", "market_overrides", "resume_points", "user_events"):
            c.execute(f"DELETE FROM {t}")
        c.execute("UPDATE alerts SET status='deleted'")
    asyncio.run(db.run(q))
    yield client
    from tests.test_verified_guests import OPEN
    for c in list(OPEN):
        c.end()
    asyncio.run(db.run(q))


def tour(client, **kw):
    c = Call(client, **kw)
    c.say("Judge demo")
    c.keys(JUDGE)
    c.keys("1")
    return c, c.keys(CODE)


def watch(app, now=NIGHT):
    asyncio.run(check_once(app.state.twilio, now=now))
    return app.state.twilio.calls.created


def test_the_tour_ends_with_a_real_call_even_at_night(on, app):
    c = Call(on)
    assert "judge code" in c.say("I'm a judge")
    a = c.keys(JUDGE)
    assert "press 1" in a.lower() and "automated" in a and app.state.twilio.verify.sent == []
    assert "six digit code" in c.keys("1") and app.state.twilio.verify.sent == [(ME, "sms")]
    a = c.keys(CODE)
    assert "hang up" in a.lower() and "30 seconds" in a
    assert watch(app) == []                                         # not while they are on the line
    c.end()
    (dialed,) = watch(app)
    assert dialed["to"] == ME
    assert len(watch(app)) == 1                                     # the exception to quiet hours is one call


def test_only_this_caller_sees_the_demo_move(on, app):
    c, _ = tour(on)
    c.end()
    assert asyncio.run(db.active_overrides()) == {}
    uid = asyncio.run(db.run(lambda x: x.execute("SELECT user_id FROM verified_phones").fetchone()[0]))
    assert asyncio.run(db.active_overrides(uid)) == {"NVDA": -6.2}
    asyncio.run(db.run(lambda x: x.execute("UPDATE user_events SET expires_at=1")))
    assert asyncio.run(db.active_overrides(uid)) == {}


def test_a_wrong_code_opens_nothing_and_closes_after_three(on, app):
    c = Call(on)
    c.say("Judge demo")
    for want in ("didn't match", "didn't match", "can't check"):
        assert want in c.keys("111111")
    c.end()
    assert app.state.twilio.verify.sent == []


def test_guessing_is_locked_for_the_day(on, app, monkeypatch):
    monkeypatch.setattr("app.judges.FAILS_PER_PHONE_PER_DAY", 5)
    for _ in range(5):
        asyncio.run(db.rate_record(PhoneNumber(ME).rate_key("judge:fail")))
    c = Call(on)
    c.say("Judge demo")
    assert "can't check" in c.keys(JUDGE)
    c.end()


def test_the_judge_code_alone_never_gets_a_phone_called(on, app):
    c = Call(on)
    c.say("Judge demo")
    c.keys(JUDGE)
    c.keys("2")                                                     # no to the text
    c.end()
    assert watch(app) == [] and app.state.twilio.verify.sent == []


def test_a_judge_is_not_the_owner(on):
    c, _ = tour(on)
    assert c.say("Run the demo").startswith("owneronly")
    c.end()


def test_a_browser_judge_gets_things_to_try_instead(on, app):
    c = Call(on, frm="client:web-7")
    c.say("Judge demo")
    a = c.keys(JUDGE)
    assert "Compare" in a and "press 1" not in a.lower()
    c.end()


def test_judges_have_their_own_call_budget(on, app, monkeypatch):
    monkeypatch.setattr(get_settings(), "guest_outbound_per_day", 0)
    c, _ = tour(on)
    c.end()
    assert len(watch(app)) == 1


def test_opting_out_beats_the_judge_code(on, app):
    c = Call(on)
    c.say("Stop calling me")
    c.say("Judge demo")
    assert "press 1" not in c.keys(JUDGE).lower()
    c.end()


def test_off_without_a_code_and_the_code_is_never_kept(on, client, caplog, monkeypatch):
    c, _ = tour(on)
    c.end()

    def everything(x):
        names = [r["name"] for r in x.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return json.dumps([[list(r) for r in x.execute(f"SELECT * FROM {n}")] for n in names], default=str)
    assert JUDGE not in asyncio.run(db.run(everything))
    assert JUDGE not in " ".join(str(getattr(r, "fields", "")) + r.getMessage() for r in caplog.records)
    cfg = client.get("/admin/config", headers={"Authorization": "Bearer " + "a" * 32})
    assert cfg.json()["judge_mode"] is True and JUDGE not in cfg.text
    monkeypatch.setattr(get_settings(), "judge_code", "")
    c = Call(on)
    assert "judge code" not in c.say("Judge demo")
    c.end()


def test_the_code_has_six_digits():
    from app.config import Settings
    assert Settings(**base_settings(judge_code="012345")).judge_code == "012345"
    for bad in ("12345", "1234567", "12345a"):
        with pytest.raises(ValidationError):
            Settings(**base_settings(judge_code=bad))
