"""Admin call dashboard: the numbers every call already records (turns, interruptions,
time to first words, why it ended), summarized for a demo or a health check.

- GET /admin/dashboard  a static page with no data and no secrets in it. It asks for the
                        admin token and keeps it in memory only (never in the URL or storage).
- GET /admin/stats      the data, admin token required (same check as the other admin routes).

Nothing personal is exposed: the calls table stores no phone numbers, and call ids are
shown as their last six characters.
"""
import re
import secrets
import statistics
import time
from collections import Counter
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse

import phonenumbers

from app import db, live, mailer
from app.config import get_settings
from app.fiction import to_fiction
from app.security import require_admin

router = APIRouter()
PAGE = Path(__file__).with_name("dashboard.html").read_text(encoding="utf-8")
TARGET_FIRST_WORDS_MS = 3000
DAY = 86_400
LIVE_MAX_S = 15 * 60     # calls are cut at MAX_CALL_SECONDS; an open row older than this never closed


def _trend(rows: list[dict], now: float) -> list[dict]:
    """Calls and interruptions per 24-hour block counted back from now, oldest first."""
    blocks: dict[int, list[dict]] = {}
    for r in rows:
        blocks.setdefault(int((now - r["created_at"]) // DAY), []).append(r)
    out = []
    for ago in sorted(blocks, reverse=True):
        turns = sum(r["turns"] or 0 for r in blocks[ago])
        cuts = sum(r["interrupts"] or 0 for r in blocks[ago])
        out.append({"days_ago": ago, "calls": len(blocks[ago]), "turns": turns,
                    "interrupts_per_100_turns": round(100 * cuts / turns) if turns else None})
    return out


def summarize(rows: list[dict], alerts: dict[str, int], now: float, days: int, recent: int = 50) -> dict:
    """Pure summary of call rows. A call with no measured reply (hung up at once, or still
    live) is counted as a call but never invents a latency number."""
    rows = sorted(rows, key=lambda r: r["created_at"], reverse=True)

    def live(r: dict) -> bool:
        return r["ended_at"] is None and r["created_at"] > now - LIVE_MAX_S

    p50s = [r["p50_first_token_ms"] for r in rows if r["p50_first_token_ms"] is not None]
    p95s = [r["p95_first_token_ms"] for r in rows if r["p95_first_token_ms"] is not None]
    return {
        "generated_at": now,
        "window_days": days,
        "totals": {
            "calls": len(rows),
            "live": sum(live(r) for r in rows),
            "inbound": sum(r["direction"] == "inbound" for r in rows),
            "outbound": sum(r["direction"] == "outbound" for r in rows),
            "turns": sum(r["turns"] or 0 for r in rows),
            "interrupts": sum(r["interrupts"] or 0 for r in rows),
        },
        "latency": {
            "median_p50_ms": round(statistics.median(p50s), 1) if p50s else None,
            "worst_p95_ms": round(max(p95s), 1) if p95s else None,
            "measured_calls": len(p50s),
            "target_ms": TARGET_FIRST_WORDS_MS,
        },
        "prefetch_hits": sum(r.get("prefetch_hits") or 0 for r in rows),
        "trend": _trend(rows, now),
        "end_reasons": dict(Counter(r["end_reason"] for r in rows if r["end_reason"])),
        "modes": dict(Counter(r["mode"] for r in rows)),
        "alerts": dict(alerts),
        "recent": [{
            "id": "…" + r["call_sid"][-6:],
            "started_at": r["created_at"],
            "direction": r["direction"],
            "mode": r["mode"],
            "duration_s": round(r["ended_at"] - r["created_at"]) if r["ended_at"] is not None else None,
            "turns": r["turns"] or 0,
            "interrupts": r["interrupts"] or 0,
            "p50_ms": r["p50_first_token_ms"],
            "p95_ms": r["p95_first_token_ms"],
            # An answered call whose audio stream never connected or never closed cleanly.
            "end_reason": r["end_reason"] or (None if r["ended_at"] is not None or live(r) else "not_closed"),
            "live": live(r),
        } for r in rows[:recent]],
    }


@router.get("/admin/stats", dependencies=[Depends(require_admin)])
async def stats(days: int = Query(default=7, ge=1, le=30)):
    now = time.time()
    rows = await db.calls_since(now - days * DAY)
    s = get_settings()
    limits = {"outbound_used": await db.rate_count("outbound:global", DAY), "outbound_max": s.outbound_global_per_day,
              "inbound_used": await db.rate_count("inbound:global", DAY), "inbound_max": s.inbound_global_per_day,
              "minutes_used": round(await db.inbound_seconds(now, s.max_call_seconds) / 60, 1),
              "minutes_max": s.inbound_minutes_per_day}
    return JSONResponse({**summarize(rows, await db.alert_counts(), now, days), "limits": limits},
                        headers={"Cache-Control": "no-store"})


def _masked(phone: str) -> tuple[str, int | None]:
    try:
        num = phonenumbers.parse(phone, None)
    except phonenumbers.NumberParseException:
        return "•••" + phone[-4:], None
    return f"+{num.country_code}•••{phone[-4:]}", num.country_code


@router.get("/admin/config", dependencies=[Depends(require_admin)])
async def config():
    """The settings the running server actually uses, for checking Railway's variables from
    outside. No secrets: no tokens or keys, and the owner's phone is masked."""
    s = get_settings()
    owner, cc = _masked(s.owner_phone)
    return JSONResponse({
        "env": s.env,
        "public_base_url": s.public_base_url,
        "twilio_number": s.twilio_number,          # the public demo number
        "owner_phone": owner,
        "owner_country_code": cc,
        "owner_phone_allowed": cc in s.allowed_countries,
        "owner_is_twilio_number": s.owner_phone == s.twilio_number,
        "owner_pin_set": bool(s.owner_pin),          # whether, never the PIN
        "allowed_country_codes": sorted(s.allowed_countries),
        "watcher_enabled": s.watcher_enabled,
        "barge_in": {"ignore_backchannel": s.ignore_backchannel, "echo_prompt_filtering": s.echo_prompt_filtering,
                     "report_tokens_played": s.report_tokens_played,
                     "interrupt_sensitivity": s.interrupt_sensitivity},
        "llm_warmup": s.llm_warmup,
        "partial_prompts": s.partial_prompts,
        "web_call": s.web_call_enabled,
        "guest_alerts": bool(s.twilio_verify_service_sid),
        "fictional_companies": s.fictional_companies,
        "privacy_key_set": bool(s.privacy_key),      # whether, never the key
        "api_key_for_calls": bool(s.twilio_api_key_sid and s.twilio_api_key_secret),
        "judge_mode": bool(s.judge_code),            # whether, never the code
        "silence_seconds": s.silence_seconds,
        "model_fallback": bool(s.gemini_fallback_model),
        "email_summary": {"enabled": mailer.enabled(), "to": mailer.masked_address(s.summary_email_to)},
        "briefing": {"enabled": s.briefing_enabled, "hour": s.briefing_hour, "timezone": s.quiet_tz,
                     "symbols": s.briefing_symbol_list},
    }, headers={"Cache-Control": "no-store"})


@router.get("/admin/live", dependencies=[Depends(require_admin)])
async def live_captions():
    """What is being said on the owner's own calls right now (see app/live.py). Never stored."""
    return JSONResponse({"calls": live.snapshot()}, headers={"Cache-Control": "no-store"})


STAGE = (Path(__file__).parent / "stage.html").read_text(encoding="utf-8")


@router.get("/admin/stage", dependencies=[Depends(require_admin)])
async def stage_data():
    """The owner's call for the screen that is filmed beside the phone: no id, no number, no safe words."""
    return JSONResponse(live.stage(), headers={"Cache-Control": "no-store"})


@router.get("/stage", response_class=HTMLResponse)
async def stage():
    nonce = secrets.token_urlsafe(16)
    return HTMLResponse(STAGE.replace("__NONCE__", nonce), headers={
        "Content-Security-Policy": (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                                    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
        "Cache-Control": "no-store", "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer"})


@router.get("/admin/calls/{suffix}/timeline", dependencies=[Depends(require_admin)])
async def timeline(suffix: str):
    """One call's timeline: timings and labels only (see CallSession.event). `suffix` is the end of
    the call id as the dashboard shows it (at least six letters or digits)."""
    if not re.fullmatch(r"[A-Za-z0-9]{6,34}", suffix):
        raise HTTPException(status_code=400, detail="give the end of a call id: 6 to 34 letters or digits")
    call = await db.find_call(suffix)
    events = await db.call_events(call["call_sid"]) if call else []
    if call is None or not events:
        raise HTTPException(status_code=404, detail="no timeline for that call")
    return JSONResponse({"id": "…" + call["call_sid"][-6:], "mode": call["mode"], "direction": call["direction"],
                         "started_at": call["created_at"], "events": events},
                        headers={"Cache-Control": "no-store"})


@router.get("/admin/dashboard", response_class=HTMLResponse)
async def dashboard():
    nonce = secrets.token_urlsafe(16)
    page = re.sub(r'(<option value="[A-Z]+">)([A-Z]+)', lambda m: m[1] + to_fiction(m[2]), PAGE)
    return HTMLResponse(page.replace("__NONCE__", nonce), headers={
        "Content-Security-Policy": (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                                    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
        "Cache-Control": "no-store",
        "X-Frame-Options": "DENY",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    })
