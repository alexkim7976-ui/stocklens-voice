"""Verify the deployed StockLens Voice from the outside, and keep a report.

    python scripts/verify_deploy.py                 # read-only checks
    python scripts/verify_deploy.py --call test     # also have the server call OWNER_PHONE, and follow it
    python scripts/verify_deploy.py --call briefing # the same with the morning briefing call

Checks https://stocklens-voice-production.up.railway.app (VERIFY_BASE overrides it; the
PUBLIC_BASE_URL in a local .env is ignored, since it often points at localhost).
Reads .env (ADMIN_TOKEN, TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_NUMBER).
GITHUB_TOKEN is optional (only needed if the repository is private).

Checks: the server is up and runs the same commit as your local HEAD; the GitHub Actions
results for that commit; the settings the server really uses (the Twilio number, whether
OWNER_PHONE can be called, the briefing); the dashboard numbers; Twilio's call log and error
alerts for the last 24 hours; and, with --call, one real call followed to its end.

The report goes to reports/verify-<time>.log and .json. Secrets are never printed: the
admin and Twilio tokens are redacted, and phone numbers other than the public demo number
are masked. Exit code 1 if any check fails.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

import phonenumbers

FINAL = {"completed", "busy", "no-answer", "failed", "canceled"}
RECENT_CALLS = 5
_PHONE = re.compile(r"(?:\+|%2B)?\d{8,15}")


@dataclass
class Check:
    name: str
    status: str            # pass | fail | warn | info
    detail: str
    data: dict = field(default_factory=dict)


def mask(phone: str) -> str:
    raw = phone.replace("%2B", "+")
    try:
        num = phonenumbers.parse(raw if raw.startswith("+") else "+" + raw, None)
        return f"+{num.country_code}•••{raw[-4:]}"
    except phonenumbers.NumberParseException:
        return "•••" + raw[-4:]


def mask_numbers(text: str, keep: str = "") -> str:
    keep_digits = re.sub(r"\D", "", keep)
    return _PHONE.sub(lambda m: m.group(0) if keep_digits and keep_digits in m.group(0) else mask(m.group(0)), text)


def repo_slug(remote: str) -> str | None:
    m = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?/?$", remote.strip())
    return f"{m.group(1)}/{m.group(2)}" if m else None


# ---------------- the checks ----------------

def _server(base, get):
    try:
        r = get(f"{base}/readyz", timeout=15)
        ok = r.status_code == 200 and r.json().get("db") is True
        return Check("server", "pass" if ok else "fail",
                     "server and database ready" if ok else f"/readyz returned HTTP {r.status_code}")
    except Exception as e:  # noqa: BLE001
        return Check("server", "fail", f"could not reach {base} ({type(e).__name__})")


def _commit(base, get, head):
    try:
        running = get(f"{base}/version", timeout=15).json().get("commit", "unknown")
    except Exception:  # noqa: BLE001
        running = "unknown"
    if running == "unknown" or not head:
        return Check("deployed_commit", "warn", "the server doesn't report its commit (older build, or not on Railway)",
                     {"running": running, "local": head})
    if running[:7] == head[:7]:
        return Check("deployed_commit", "pass", f"server runs {running[:7]}, the same as your local HEAD",
                     {"running": running})
    return Check("deployed_commit", "fail",
                 f"server runs {running[:7]} but your local HEAD is {head[:7]}: push, then wait until the Railway "
                 "deploy is ACTIVE", {"running": running, "local": head})


def _ci(get, head, repo, gh_token):
    if not repo:
        return [Check("ci_tests", "warn", "no GitHub remote found"), Check("ci_live", "warn", "no GitHub remote")]
    headers = {"Accept": "application/vnd.github+json"}
    if gh_token:
        headers["Authorization"] = f"Bearer {gh_token}"
    try:
        r = get(f"https://api.github.com/repos/{repo}/actions/runs", headers=headers, timeout=15,
                params={"per_page": 50})
        ok = r.status_code == 200
        all_runs = r.json().get("workflow_runs", []) if ok else []
    except Exception:  # noqa: BLE001
        ok, all_runs = False, []
    if not ok:
        hint = "set GITHUB_TOKEN if the repository is private" if not gh_token else "check GITHUB_TOKEN"
        return [Check("ci_tests", "warn", f"couldn't read GitHub Actions ({hint})"),
                Check("ci_live", "warn", "couldn't read GitHub Actions")]
    out = []
    mine = sorted((x for x in all_runs if x.get("name") == "tests" and x.get("head_sha") == head),
                  key=lambda x: x.get("created_at", ""), reverse=True)
    if not mine:
        out.append(Check("ci_tests", "warn", f"no 'tests' run for {head[:7]} yet (it starts a few seconds after a push)"))
    else:
        run = mine[0]
        if run.get("status") != "completed":
            out.append(Check("ci_tests", "warn", f"'tests' for {head[:7]} is still {run.get('status')}: {run['html_url']}"))
        elif run.get("conclusion") == "success":
            out.append(Check("ci_tests", "pass", f"'tests' passed for {head[:7]}"))
        else:
            out.append(Check("ci_tests", "fail", f"'tests' {run.get('conclusion')} for {head[:7]}: {run['html_url']}"))
    live = sorted((x for x in all_runs if x.get("name") == "live check"), key=lambda x: x.get("created_at", ""),
                  reverse=True)
    if not live:
        out.append(Check("ci_live", "warn", "the daily 'live check' has never run: add the TWILIO_* repository "
                                            "secrets, then run it once from the Actions tab"))
    elif live[0].get("conclusion") == "success":
        out.append(Check("ci_live", "pass", f"last daily live check passed ({live[0].get('created_at', '')[:10]})"))
    else:
        out.append(Check("ci_live", "warn", f"last daily live check: {live[0].get('conclusion') or live[0].get('status')}"
                                            f" ({live[0]['html_url']})"))
    return out


def _server_config(base, get, auth, env):
    try:
        r = get(f"{base}/admin/config", headers=auth, timeout=15)
    except Exception as e:  # noqa: BLE001
        return [Check("admin_token", "fail", f"couldn't ask the server ({type(e).__name__})")], None
    if r.status_code == 401:
        return [Check("admin_token", "fail", "the server rejected ADMIN_TOKEN from .env: it differs from Railway's")], None
    if r.status_code == 404:
        return [Check("admin_token", "fail", "the server has no /admin/config yet: push this version and wait for "
                                             "the deploy")], None
    cfg = r.json()
    out = [Check("admin_token", "pass", "ADMIN_TOKEN matches the server's")]
    want = env.get("TWILIO_NUMBER", "")
    if cfg.get("twilio_number") == want:
        out.append(Check("server_number", "pass", f"Railway's TWILIO_NUMBER is {want}, the same as .env"))
    else:
        out.append(Check("server_number", "fail", f"Railway's TWILIO_NUMBER is {cfg.get('twilio_number')} but .env "
                                                  f"has {want}: alert and briefing calls would come from the wrong "
                                                  "number. Fix it in Railway Variables"))
    if cfg.get("owner_is_twilio_number"):
        out.append(Check("owner_phone", "fail", "OWNER_PHONE is the Twilio number itself: set it to your own phone"))
    elif not cfg.get("owner_phone_allowed"):
        out.append(Check("owner_phone", "fail", f"OWNER_PHONE {cfg.get('owner_phone')} is outside ALLOWED_COUNTRY_CODES "
                                                f"{cfg.get('allowed_country_codes')}: the server will refuse to call it"))
    else:
        out.append(Check("owner_phone", "pass", f"OWNER_PHONE {cfg.get('owner_phone')} can be called"
                         + ("; owner PIN is set, so calls from it can unlock the owner's alerts"
                            if cfg.get("owner_pin_set") else "; no OWNER_PIN, so calls from it are guests")))
    bi = cfg.get("barge_in")
    if bi is None:
        out.append(Check("barge_in", "warn", "the server is older than the barge-in settings (push and deploy)"))
    else:
        out.append(Check("barge_in", "info", ", ".join([
            "backchannel ignored" if bi.get("ignore_backchannel") else "backchannel interrupts",
            "echo filter on" if bi.get("echo_prompt_filtering") else "echo filter off",
            "tokens-played on" if bi.get("report_tokens_played") else "tokens-played off",
            f"sensitivity {bi.get('interrupt_sensitivity')}"]), {"barge_in": bi}))
    b = cfg.get("briefing", {})
    out.append(Check("briefing", "info",
                     (f"morning briefing ON, weekdays at {b.get('hour')}:00 {b.get('timezone')}" if b.get("enabled")
                      else "morning briefing is OFF (BRIEFING_ENABLED=false)") + f", stocks {b.get('symbols')}",
                     {"briefing": b, "watcher_enabled": cfg.get("watcher_enabled"), "llm_warmup": cfg.get("llm_warmup"),
                      "env": cfg.get("env")}))
    if "partial_prompts" not in cfg:
        out.append(Check("features", "warn", "the server is older than partial prompts and the summary email "
                                             "(push and deploy)"))
    else:
        mail = cfg.get("email_summary") or {}
        out.append(Check("features", "info", ", ".join([
            "partial prompts ON (lookups start while the caller talks)" if cfg["partial_prompts"]
            else "partial prompts OFF",
            f"call summary email ON to {mail.get('to')}" if mail.get("enabled")
            else "call summary email OFF (set SENDGRID_API_KEY, SUMMARY_EMAIL_TO, SUMMARY_EMAIL_FROM)"]),
            {"partial_prompts": cfg["partial_prompts"], "email_summary": mail}))
        if "web_call" in cfg:
            out.append(Check("reach", "info", ", ".join([
                "browser calls ON (/call)" if cfg["web_call"] else "browser calls OFF (./twilio_setup.sh --web-call)",
                "guest alert calls ON (Twilio Verify)" if cfg["guest_alerts"]
                else "guest alert calls OFF (./twilio_setup.sh --guest-alerts)"])))
        if "judge_mode" in cfg:
            out.append(Check("showcase", "warn" if cfg["fictional_companies"] else "info", ", ".join([
                "judge tour ON" if cfg["judge_mode"] else "judge tour OFF (set JUDGE_CODE, 6 digits)",
                "made-up company names ON (switch off before ./test.sh live or quality)" if cfg["fictional_companies"]
                else "real company names (FICTIONAL_COMPANIES=true while recording the video)"])))
        if "privacy_key_set" in cfg:
            out.append(Check("secrets", "info" if cfg["privacy_key_set"] else "warn", ", ".join([
                "PRIVACY_KEY is set" if cfg["privacy_key_set"]
                else "no PRIVACY_KEY: changing ADMIN_TOKEN would forget who opted out (./twilio_setup.sh --privacy-key)",
                "Twilio calls use an API key" if cfg["api_key_for_calls"] else "Twilio calls use the account's auth token"])))
        if "model_fallback" in cfg:
            out.append(Check("model_fallback", "info", "a second Gemini model takes over if the first one fails"
                             if cfg["model_fallback"] else "no backup model (set GEMINI_FALLBACK_MODEL)"))
    return out, cfg


def _dashboard(base, get, auth):
    try:
        r = get(f"{base}/admin/stats", headers=auth, timeout=15, params={"days": 7})
        d = r.json() if r.status_code == 200 else None
    except Exception:  # noqa: BLE001
        d = None
    if d is None:
        return Check("dashboard", "fail", "couldn't read /admin/stats")
    t, lat = d["totals"], d["latency"]
    secs = lambda ms: "–" if ms is None else f"{ms / 1000:.2f} s"  # noqa: E731
    not_closed = d.get("end_reasons", {}).get("not_closed", 0)
    detail = (f"{t['calls']} calls in 7 days ({t['inbound']} in, {t['outbound']} out), median first words "
              f"{secs(lat['median_p50_ms'])}, worst p95 {secs(lat['worst_p95_ms'])}")
    if not_closed:
        detail += f", {not_closed} not closed"
    slow = lat["median_p50_ms"] is not None and lat["median_p50_ms"] > lat["target_ms"]
    return Check("dashboard", "warn" if slow else "pass", detail,
                 {"totals": t, "latency": lat, "end_reasons": d.get("end_reasons", {}), "modes": d.get("modes", {}),
                  "recent": d.get("recent", [])[:RECENT_CALLS]})


def _recent_calls(dashboard: Check) -> Check:
    """The last few calls one by one, as the server recorded them (turns, interruptions the
    caller made that Twilio reported, time to first words, how it ended)."""
    rows = dashboard.data.get("recent", [])
    secs = lambda ms: "–" if ms is None else f"{ms / 1000:.2f} s"  # noqa: E731
    lines = [f"{r.get('id')} {r.get('mode')}: {r.get('turns', 0)} turns, {r.get('interrupts', 0)} interruptions, "
             f"first words {secs(r.get('p50_ms'))}, {'live' if r.get('live') else (r.get('end_reason') or '–')}"
             for r in rows]
    return Check("recent_calls", "info", ("last calls, newest first: " + " | ".join(lines)) if lines else "no calls yet",
                 {"calls": rows})


def _twilio(client, demo_number, since):
    out = []
    try:
        calls = list(client.calls.list(start_time_after=since, limit=200))
        by = Counter(c.status for c in calls)
        out.append(Check("twilio_calls", "info",
                         f"{len(calls)} calls in the last 24 hours: " + (", ".join(f"{k} {n}" for k, n in by.items())
                                                                         or "none"),
                         {"by_status": dict(by), "by_direction": dict(Counter(c.direction for c in calls))}))
    except Exception as e:  # noqa: BLE001
        out.append(Check("twilio_calls", "warn", f"couldn't read Twilio's call log ({type(e).__name__})"))
    try:
        alerts = list(client.monitor.v1.alerts.list(start_date=since, limit=50))
    except Exception as e:  # noqa: BLE001
        out.append(Check("twilio_errors", "warn", f"couldn't read Twilio's error alerts ({type(e).__name__})"))
        return out
    if not alerts:
        out.append(Check("twilio_errors", "pass", "no Twilio error alerts in the last 24 hours"))
        return out
    codes = Counter(str(a.error_code) for a in alerts)
    out.append(Check("twilio_errors", "warn",
                     f"{len(alerts)} Twilio error alerts in the last 24 hours: "
                     + ", ".join(f"{c} ×{n}" for c, n in codes.items())
                     + " (see https://www.twilio.com/docs/api/errors/<code>)",
                     {"alerts": [{"code": str(a.error_code), "call": a.resource_sid,
                                  "text": mask_numbers(str(a.alert_text or ""), demo_number)[:300]} for a in alerts]}))
    return out


def _server_record(base, get, auth, sid, sleep):
    """The server's own numbers for this call (turns, first words), from /admin/stats.
    The row is written when the WebSocket closes, a moment after Twilio reports the end."""
    for _ in range(4):
        try:
            r = get(f"{base}/admin/stats", headers=auth, timeout=15, params={"days": 1})
            rows = r.json().get("recent", []) if r.status_code == 200 else []
        except Exception:  # noqa: BLE001
            rows = []
        row = next((x for x in rows if x.get("id") == "…" + sid[-6:]), None)
        if row is not None and not row.get("live"):
            return row
        sleep(2)
    return None


def _real_call(base, auth, client, place, post, sleep, timeout_s, get=None):
    path = "/admin/briefing/call-now" if place == "briefing" else "/admin/call"
    try:
        r = post(f"{base}{path}", headers=auth, json={}, timeout=30)
    except Exception as e:  # noqa: BLE001
        return Check("real_call", "fail", f"couldn't ask the server to call ({type(e).__name__})")
    body = r.json() if hasattr(r, "json") else {}
    if r.status_code != 200:
        return Check("real_call", "fail", f"the server refused the {place} call: HTTP {r.status_code} "
                                          f"{body.get('detail', '')}".rstrip())
    sid = body.get("call_sid") or body.get("call")
    if not sid:
        return Check("real_call", "warn", f"the server answered but gave no call id: {body}")
    fetch = getattr(client, "fetch_call", None) or (lambda s: client.calls(s).fetch())
    waited, c = 0.0, None
    while waited <= timeout_s:
        c = fetch(sid)
        if c.status in FINAL:
            break
        sleep(3)
        waited += 3
    data = {"call": sid, "status": c.status, "answered_by": c.answered_by, "duration_s": c.duration}
    if c.status not in FINAL:
        return Check("real_call", "warn", f"{place} call still {c.status} after {int(timeout_s)} s", data)
    if c.status != "completed":
        return Check("real_call", "warn", f"{place} call ended {c.status}: nobody picked up, or the carrier "
                                          "refused it (check the twilio_errors line)", data)
    if (c.answered_by or "").startswith("machine") or c.answered_by == "fax":
        return Check("real_call", "warn", f"{place} call went to voicemail ({c.answered_by}), so it heard only "
                                          "the short goodbye", data)
    # Twilio decides "person or voicemail" while the call goes on, so a quick hang-up has no verdict.
    by = c.answered_by if c.answered_by not in (None, "unknown") else "someone (no verdict from Twilio)"
    detail = f"{place} call answered by {by}, {c.duration} s long"
    if get is None:
        return Check("real_call", "pass", detail, data)
    row = _server_record(base, get, auth, sid, sleep)
    if row is None:
        return Check("real_call", "warn", detail + ", but the server has no record of a conversation for it: the "
                                                   "audio may not have connected, or it was hung up before the first word "
                                                   "(see Railway logs)", data)
    data["server"] = row
    p50 = "–" if row.get("p50_ms") is None else f"{row['p50_ms'] / 1000:.2f} s"
    return Check("real_call", "pass", detail + f"; server: {row.get('turns', 0)} turns, first words {p50}, "
                                               f"{row.get('interrupts', 0)} interruptions, ended "
                                               f"{row.get('end_reason') or '–'}", data)


DEFAULT_BASE = "https://stocklens-voice-production.up.railway.app"


def deployed_base(env: dict) -> str:
    """The DEPLOYED server's address. A local .env often has PUBLIC_BASE_URL=http://localhost:8000
    for the simulator, so it is ignored here: VERIFY_BASE (or LIVE_BASE) overrides the default."""
    return (env.get("VERIFY_BASE") or env.get("LIVE_BASE") or DEFAULT_BASE).rstrip("/")


def run_checks(env: dict, get, client, head: str, repo: str | None, post=None, place: str | None = None,
               sleep=time.sleep, call_timeout_s: float = 150, gh_token: str | None = None,
               now: datetime | None = None) -> list[Check]:
    base = deployed_base(env)
    auth = {"Authorization": f"Bearer {env.get('ADMIN_TOKEN', '')}"}
    since = (now or datetime.now(timezone.utc)) - timedelta(hours=24)
    checks = [_server(base, get), _commit(base, get, head), *_ci(get, head, repo, gh_token)]
    cfg_checks, _ = _server_config(base, get, auth, env)
    checks += cfg_checks
    dash = _dashboard(base, get, auth)
    checks += [dash, _recent_calls(dash)]
    checks += _twilio(client, env.get("TWILIO_NUMBER", ""), since)
    if place:
        if any(c.name in ("server", "admin_token") and c.status == "fail" for c in checks):
            checks.append(Check("real_call", "fail", "not placed: the server or the admin token check failed first"))
        else:
            checks.append(_real_call(base, auth, client, place, post, sleep, call_timeout_s, get))
    return checks


# ---------------- report ----------------

def write_report(checks: list[Check], directory: str, secrets: list[str]) -> dict:
    os.makedirs(directory, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")

    def redact(text: str) -> str:
        for s in secrets:
            if s:
                text = text.replace(s, "[redacted]")
        return text

    summary = dict(Counter(c.status for c in checks))
    for k in ("pass", "fail", "warn", "info"):
        summary.setdefault(k, 0)
    lines = [f"Deployment check {time.strftime('%Y-%m-%d %H:%M:%S')}", ""]
    lines += [f"  {c.status.upper():5s} {c.name:16s} {c.detail}" for c in checks]
    lines += ["", f"{summary['pass']} passed, {summary['warn']} warnings, {summary['fail']} failed"]
    paths = {"log": os.path.join(directory, f"verify-{stamp}.log"),
             "json": os.path.join(directory, f"verify-{stamp}.json")}
    with open(paths["log"], "w", encoding="utf-8") as f:
        f.write(redact("\n".join(lines)) + "\n")
    with open(paths["json"], "w", encoding="utf-8") as f:
        f.write(redact(json.dumps({"summary": summary, "checks": [asdict(c) for c in checks]}, indent=1,
                                  ensure_ascii=False)))
    return paths


def main() -> None:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import httpx
    from twilio.rest import Client
    from live_call import parse_env

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--call", choices=["test", "briefing"], help="also place one real call to OWNER_PHONE")
    args = ap.parse_args()
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**parse_env(os.path.join(root, ".env")),
           **{k: v for k, v in os.environ.items() if k in ("PUBLIC_BASE_URL", "ADMIN_TOKEN", "TWILIO_ACCOUNT_SID",
                                                          "TWILIO_AUTH_TOKEN", "TWILIO_NUMBER", "GITHUB_TOKEN",
                                                          "VERIFY_BASE", "LIVE_BASE")}}
    print(f"Checking {deployed_base(env)}")
    missing = [k for k in ("ADMIN_TOKEN", "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_NUMBER")
               if not env.get(k)]
    if missing:
        sys.exit(f"Missing in .env: {', '.join(missing)}")

    def git(*a):
        return subprocess.run(["git", *a], cwd=root, capture_output=True, text=True).stdout.strip()

    if args.call:
        print(f"This rings OWNER_PHONE now ({args.call} call). Pick up and say a few words, then hang up.")
    checks = run_checks(env, httpx.get, Client(env["TWILIO_ACCOUNT_SID"], env["TWILIO_AUTH_TOKEN"]),
                        git("rev-parse", "HEAD"), repo_slug(git("remote", "get-url", "origin")), post=httpx.post,
                        place=args.call, gh_token=env.get("GITHUB_TOKEN"))
    colors = {"pass": "32", "fail": "31", "warn": "33", "info": "36"}
    for c in checks:
        print(f"  \033[{colors[c.status]}m{c.status.upper():5s}\033[0m {c.name:16s} {c.detail}")
    paths = write_report(checks, os.path.join(root, "reports"),
                         [env["ADMIN_TOKEN"], env["TWILIO_AUTH_TOKEN"], env.get("GITHUB_TOKEN", "")])
    n = Counter(c.status for c in checks)
    print(f"\n{n['pass']} passed, {n['warn']} warnings, {n['fail']} failed")
    print(f"report: {os.path.relpath(paths['log'], root)}")
    sys.exit(1 if n["fail"] else 0)


if __name__ == "__main__":
    main()
