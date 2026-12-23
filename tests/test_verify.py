"""Deployment verification (scripts/verify_deploy.py) and the two server endpoints it reads.
Written before the code. Everything here runs offline with fakes."""
import json
import os
import sys
from datetime import datetime, timezone
from types import SimpleNamespace as N

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

ADMIN = {"Authorization": "Bearer " + "a" * 32}
SHA = "d4e329e" + "0" * 33
BASE = "https://stocklens.example"


# ================= server: /version and /admin/config =================

def test_version_reports_the_railway_commit(client, monkeypatch):
    monkeypatch.setenv("RAILWAY_GIT_COMMIT_SHA", SHA)
    body = client.get("/version").json()
    assert body["commit"] == SHA and body["started_at"] > 0


def test_version_without_railway_says_unknown(client, monkeypatch):
    monkeypatch.delenv("RAILWAY_GIT_COMMIT_SHA", raising=False)
    assert client.get("/version").json()["commit"] == "unknown"


def test_config_needs_the_admin_token(client):
    assert client.get("/admin/config").status_code == 401


def test_config_shows_what_the_server_uses_and_no_secrets(client):
    r = client.get("/admin/config", headers=ADMIN)
    body = r.json()
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert body["twilio_number"] == "+12025550100"
    assert body["owner_phone"] == "+1•••0123" and body["owner_country_code"] == 1
    assert body["owner_phone_allowed"] is True and body["owner_is_twilio_number"] is False
    assert body["briefing"] == {"enabled": False, "hour": 9, "timezone": "America/New_York",
                                "symbols": ["NVDA", "AAPL", "MSFT"]}
    assert set(body) >= {"env", "public_base_url", "watcher_enabled", "llm_warmup", "allowed_country_codes"}
    assert body["owner_pin_set"] is False
    assert body["barge_in"] == {"ignore_backchannel": True, "echo_prompt_filtering": True,
                                "report_tokens_played": True, "interrupt_sensitivity": "high"}
    for secret in ("test_auth_token_123", "a" * 32, "+12025550123", "GEMINI", "test-model"):
        assert secret not in r.text, secret


# ================= the checks, with fakes =================

import verify_deploy as v  # noqa: E402


class Resp:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body if body is not None else {}

    def json(self):
        return self._body


CONFIG = {"env": "prod", "public_base_url": BASE, "twilio_number": "+15187494251", "owner_phone": "+1•••7610",
          "owner_country_code": 1, "owner_phone_allowed": True, "owner_is_twilio_number": False,
          "allowed_country_codes": [1, 82], "watcher_enabled": True, "llm_warmup": True,
          "briefing": {"enabled": True, "hour": 9, "timezone": "America/New_York", "symbols": ["NVDA"]}}
STATS = {"totals": {"calls": 12, "live": 0, "inbound": 10, "outbound": 2, "turns": 80, "interrupts": 5},
         "latency": {"median_p50_ms": 1600.0, "worst_p95_ms": 3300.0, "measured_calls": 9, "target_ms": 3000},
         "end_reasons": {"caller_hangup": 10, "not_closed": 1}, "modes": {"inbound": 10, "briefing": 2},
         "recent": [{"id": "…abcdef", "mode": "inbound", "end_reason": "not_closed", "live": False, "turns": 0,
                     "started_at": 1.0, "p50_ms": None}]}


def runs(tests="success", live="success", tests_status="completed"):
    return {"workflow_runs": [
        {"name": "tests", "head_sha": SHA, "status": tests_status, "conclusion": tests if tests_status == "completed" else None,
         "html_url": "https://github.com/o/r/actions/runs/1", "created_at": "2026-12-20T08:21:00Z"},
        {"name": "live check", "head_sha": "old", "status": "completed", "conclusion": live,
         "html_url": "https://github.com/o/r/actions/runs/2", "created_at": "2026-12-20T07:00:00Z"}]}


def fake_get(version=SHA, config=CONFIG, stats=STATS, gh=None, gh_status=200, ready=200):
    seen = []

    def get(url, headers=None, timeout=15, params=None):
        seen.append((url, (headers or {}).get("Authorization")))
        auth = (headers or {}).get("Authorization") == "Bearer tok"
        if url == f"{BASE}/readyz":
            return Resp(ready, {"db": ready == 200})
        if url == f"{BASE}/version":
            return Resp(200, {"commit": version, "started_at": 1.0})
        if url == f"{BASE}/admin/config":
            return Resp(200, config) if auth else Resp(401, {"detail": "unauthorized"})
        if url == f"{BASE}/admin/stats":
            return Resp(200, stats) if auth else Resp(401, {"detail": "unauthorized"})
        if url.startswith("https://api.github.com/repos/o/r/actions/runs"):
            return Resp(gh_status, gh if gh is not None else runs())
        raise AssertionError(url)
    get.seen = seen
    return get


def call(status="completed", direction="inbound", answered_by=None, duration="40", sid="CA1", frm="+821012345678"):
    return N(sid=sid, status=status, direction=direction, answered_by=answered_by, duration=duration,
             from_=frm, to="+15187494251", start_time=datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc))


def twilio(calls=None, alerts=None, fetched=None):
    fetched = list(fetched or [])
    return N(calls=N(list=lambda **kw: calls if calls is not None else [call()]),
             monitor=N(v1=N(alerts=N(list=lambda **kw: alerts or []))),
             fetch_call=lambda sid: fetched.pop(0) if len(fetched) > 1 else fetched[0])


def env(**kw):
    return {"PUBLIC_BASE_URL": "http://localhost:8000", "VERIFY_BASE": BASE, "ADMIN_TOKEN": "tok", "TWILIO_NUMBER": "+15187494251", **kw}


def run(get=None, client=None, head=SHA, repo="o/r", **kw):
    return v.run_checks(env(), get or fake_get(), client or twilio(), head, repo, **kw)


def by_name(checks):
    return {c.name: c for c in checks}


def test_everything_in_order_has_no_failures():
    checks = by_name(run())
    assert [c.name for c in run()][:4] == ["server", "deployed_commit", "ci_tests", "ci_live"]
    assert all(c.status != "fail" for c in checks.values()), [(c.name, c.detail) for c in checks.values()]
    assert checks["deployed_commit"].status == "pass" and "d4e329e" in checks["deployed_commit"].detail
    assert checks["server_number"].status == "pass"
    assert checks["dashboard"].status == "pass" and "12 calls" in checks["dashboard"].detail


def test_old_commit_on_the_server_fails_and_says_why():
    c = by_name(run(get=fake_get(version="c0f6e7f" + "1" * 33)))["deployed_commit"]
    assert c.status == "fail" and "c0f6e7f" in c.detail and "d4e329e" in c.detail and "deploy" in c.detail


def test_unknown_commit_is_a_warning():
    assert by_name(run(get=fake_get(version="unknown")))["deployed_commit"].status == "warn"


def test_ci_states():
    assert by_name(run(get=fake_get(gh=runs(tests="failure"))))["ci_tests"].status == "fail"
    assert by_name(run(get=fake_get(gh=runs(tests_status="in_progress"))))["ci_tests"].status == "warn"
    assert by_name(run(get=fake_get(gh={"workflow_runs": []})))["ci_tests"].status == "warn"
    assert by_name(run(get=fake_get(gh_status=404)))["ci_tests"].status == "warn"
    live = by_name(run(get=fake_get(gh=runs(live="failure"))))["ci_live"]
    assert live.status == "warn" and "runs/2" in live.detail


def test_railway_using_another_number_fails():
    cfg = {**CONFIG, "twilio_number": "+19342217610"}
    c = by_name(run(get=fake_get(config=cfg)))["server_number"]
    assert c.status == "fail" and "+19342217610" in c.detail and "Railway" in c.detail


def test_owner_phone_problems_fail():
    bad = {**CONFIG, "owner_phone_allowed": False}
    assert by_name(run(get=fake_get(config=bad)))["owner_phone"].status == "fail"
    same = {**CONFIG, "owner_is_twilio_number": True}
    assert by_name(run(get=fake_get(config=same)))["owner_phone"].status == "fail"


def test_admin_token_rejected_fails_clearly():
    checks = by_name(v.run_checks(env(ADMIN_TOKEN="wrong"), fake_get(), twilio(), SHA, "o/r"))
    assert checks["admin_token"].status == "fail" and "ADMIN_TOKEN" in checks["admin_token"].detail


def test_dashboard_mentions_unclosed_calls_and_slow_p95():
    d = by_name(run())["dashboard"]
    assert "1 not closed" in d.detail and d.data["latency"]["worst_p95_ms"] == 3300.0


def test_twilio_calls_and_errors_are_summarised_with_numbers_masked():
    alerts = [N(error_code="11200", alert_text="Msg=HTTP retrieval failure&To=+821012345678", date_created=None,
                resource_sid="CA9")]
    calls = [call(), call(status="failed", sid="CA2"), call(status="no-answer", direction="outbound-api", sid="CA3")]
    checks = by_name(run(client=twilio(calls=calls, alerts=alerts)))
    c, e = checks["twilio_calls"], checks["twilio_errors"]
    assert "3 calls" in c.detail and c.data["by_status"] == {"completed": 1, "failed": 1, "no-answer": 1}
    assert e.status == "warn" and "11200" in e.detail and "+821012345678" not in json.dumps(e.data)
    assert "+82•••5678" in json.dumps(e.data, ensure_ascii=False)


def test_no_twilio_errors_passes():
    assert by_name(run())["twilio_errors"].status == "pass"


# ================= optional real call =================

def test_real_call_is_followed_to_the_end(monkeypatch):
    posted = []

    def post(url, headers=None, json=None, timeout=30):
        posted.append(url)
        return Resp(200, {"ok": True, "call_sid": "CAreal", "briefing": "placed", "call": "CAreal"})

    ringing, done = call(status="ringing", sid="CAreal"), call(status="completed", sid="CAreal", answered_by="human",
                                                               duration="35", direction="outbound-api")
    client = twilio(fetched=[ringing, done])
    stats = {**STATS, "recent": [{"id": "…CAreal", "mode": "briefing", "turns": 2, "interrupts": 0, "p50_ms": 900.0,
                                  "p95_ms": 1200.0, "end_reason": "caller_hangup", "live": False, "started_at": 1.0}]}
    checks = by_name(run(get=fake_get(stats=stats), client=client, post=post, place="briefing", sleep=lambda s: None,
                         call_timeout_s=5))
    assert posted == [f"{BASE}/admin/briefing/call-now"]
    c = checks["real_call"]
    assert c.status == "pass" and "answered by human" in c.detail and "35 s" in c.detail


def test_real_call_not_answered_is_a_warning_and_voicemail_is_named(monkeypatch):
    post = lambda url, **kw: Resp(200, {"ok": True, "call_sid": "CAx"})  # noqa: E731
    c = by_name(run(client=twilio(fetched=[call(status="no-answer", sid="CAx")]), post=post, place="test",
                    sleep=lambda s: None))["real_call"]
    assert c.status == "warn" and "no-answer" in c.detail
    vm = by_name(run(client=twilio(fetched=[call(status="completed", answered_by="machine_start", sid="CAx")]),
                     post=post, place="test", sleep=lambda s: None))["real_call"]
    assert vm.status == "warn" and "voicemail" in vm.detail


def test_real_call_refused_by_the_server_fails():
    post = lambda url, **kw: Resp(429, {"detail": "daily outbound limit reached"})  # noqa: E731
    c = by_name(run(post=post, place="test", sleep=lambda s: None))["real_call"]
    assert c.status == "fail" and "429" in c.detail and "daily outbound limit" in c.detail


def test_no_real_call_unless_asked():
    assert "real_call" not in by_name(run())


# ================= report =================

def test_report_is_written_as_log_and_json_without_secrets(tmp_path):
    checks = run()
    paths = v.write_report(checks, str(tmp_path), secrets=["tok", "AUTHTOKEN"])
    log, js = open(paths["log"]).read(), json.load(open(paths["json"]))
    assert "deployed_commit" in log and js["summary"]["fail"] == 0
    assert "Bearer tok" not in log and "Bearer tok" not in json.dumps(js)


def test_repo_slug_from_git_remote():
    assert v.repo_slug("https://github.com/alexkim7976-ui/stocklens-voice.git") == "alexkim7976-ui/stocklens-voice"
    assert v.repo_slug("git@github.com:o/r.git") == "o/r"
    assert v.repo_slug("https://gitlab.com/o/r") is None


def test_a_localhost_public_base_url_in_env_is_ignored():
    assert v.deployed_base({"PUBLIC_BASE_URL": "http://localhost:8000"}) == v.DEFAULT_BASE
    assert v.deployed_base({"LIVE_BASE": "https://x.test/"}) == "https://x.test"
    assert v.deployed_base({"VERIFY_BASE": "https://y.test", "LIVE_BASE": "https://x.test"}) == "https://y.test"


def test_no_real_call_when_the_server_is_unreachable_or_the_token_is_wrong():
    posted = []
    post = lambda url, **kw: posted.append(url)  # noqa: E731
    c = by_name(run(get=fake_get(ready=503), post=post, place="test", sleep=lambda s: None))
    assert c["real_call"].status == "fail" and posted == []
    c = by_name(v.run_checks(env(ADMIN_TOKEN="wrong"), fake_get(), twilio(), SHA, "o/r", post=post, place="test"))
    assert c["real_call"].status == "fail" and posted == []


def test_after_an_answered_call_the_servers_own_numbers_for_it_are_added():
    post = lambda url, **kw: Resp(200, {"ok": True, "call_sid": "CAx"})  # noqa: E731
    done = call(status="completed", answered_by="human", duration="26", sid="CAreal" + "z" * 20 + "abc123")
    stats = {**STATS, "recent": [{"id": "…abc123", "mode": "outbound_test", "turns": 3, "interrupts": 1,
                                  "p50_ms": 1400.0, "p95_ms": 2100.0, "end_reason": "caller_hangup", "live": False,
                                  "started_at": 1.0}, *STATS["recent"]]}
    post2 = lambda url, **kw: Resp(200, {"ok": True, "call_sid": done.sid})  # noqa: E731
    c = by_name(run(get=fake_get(stats=stats), client=twilio(fetched=[done]), post=post2, place="test",
                    sleep=lambda s: None))["real_call"]
    assert c.status == "pass" and "3 turns" in c.detail and "first words 1.40 s" in c.detail
    assert c.data["server"]["p95_ms"] == 2100.0


def test_an_answered_call_the_server_never_heard_from_is_flagged():
    done = call(status="completed", answered_by="human", duration="26", sid="CA" + "q" * 26 + "zzz999")
    post = lambda url, **kw: Resp(200, {"ok": True, "call_sid": done.sid})  # noqa: E731
    c = by_name(run(client=twilio(fetched=[done]), post=post, place="test", sleep=lambda s: None))["real_call"]
    assert c.status == "warn" and "no record" in c.detail


def test_recent_calls_are_listed_one_by_one_with_interruptions():
    rows = [{"id": "…aaa111", "direction": "outbound", "mode": "outbound_test", "turns": 3, "interrupts": 0,
             "p50_ms": 1500.0, "p95_ms": 2000.0, "end_reason": "caller_hangup", "live": False, "started_at": 1.0,
             "duration_s": 40},
            {"id": "…bbb222", "direction": "inbound", "mode": "inbound", "turns": 0, "interrupts": 0,
             "p50_ms": None, "p95_ms": None, "end_reason": "not_closed", "live": False, "started_at": 0.5,
             "duration_s": None}]
    c = by_name(run(get=fake_get(stats={**STATS, "recent": rows})))["recent_calls"]
    assert c.status == "info" and len(c.data["calls"]) == 2
    assert "…aaa111 outbound_test: 3 turns, 0 interruptions, first words 1.50 s, caller_hangup" in c.detail
    assert "…bbb222 inbound: 0 turns" in c.detail


def test_recent_calls_are_capped_at_five():
    rows = [{**STATS["recent"][0], "id": f"…{i:06d}"} for i in range(9)]
    assert len(by_name(run(get=fake_get(stats={**STATS, "recent": rows})))["recent_calls"].data["calls"]) == 5


def test_barge_in_settings_are_reported():
    cfg = {**CONFIG, "barge_in": {"ignore_backchannel": True, "echo_prompt_filtering": False,
                                  "report_tokens_played": True, "interrupt_sensitivity": "medium"}}
    c = by_name(run(get=fake_get(config=cfg)))["barge_in"]
    assert c.status == "info" and "backchannel ignored" in c.detail and "echo filter off" in c.detail
    assert "sensitivity medium" in c.detail


def test_an_older_server_without_barge_in_settings_says_so():
    c = by_name(run())["barge_in"]
    assert c.status == "warn" and "older" in c.detail


def test_features_line_reports_partial_prompts_and_email():
    assert by_name(run())["features"].status == "warn"                       # an older server
    cfg = {**CONFIG, "partial_prompts": True, "email_summary": {"enabled": True, "to": "o•••@example.com"}}
    c = by_name(run(get=fake_get(config=cfg)))["features"]
    assert c.status == "info" and "partial prompts ON" in c.detail and "email ON to o•••@example.com" in c.detail
    off = {**CONFIG, "partial_prompts": False, "email_summary": {"enabled": False, "to": None}}
    c = by_name(run(get=fake_get(config=off)))["features"]
    assert "partial prompts OFF" in c.detail and "SENDGRID_API_KEY" in c.detail


def test_showcase_line_warns_while_the_names_are_made_up():
    base = {**CONFIG, "partial_prompts": True, "email_summary": {}, "judge_mode": True}
    c = by_name(run(get=fake_get(config={**base, "fictional_companies": False})))["showcase"]
    assert c.status == "info" and "judge tour ON" in c.detail
    c = by_name(run(get=fake_get(config={**base, "fictional_companies": True})))["showcase"]
    assert c.status == "warn" and "switch off" in c.detail
