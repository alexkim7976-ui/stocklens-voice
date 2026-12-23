"""Call summary email after an owner call, sent with Twilio SendGrid (F7).

Off unless SENDGRID_API_KEY, SUMMARY_EMAIL_TO and SUMMARY_EMAIL_FROM are all set. Only the
owner's calls send one (alert, briefing and test calls, and inbound calls after the PIN), to
the one address in SUMMARY_EMAIL_TO. The email holds facts the server already keeps (kind,
length, turns, stocks, changes saved), never what was said. A failure is logged and ignored:
email must never affect a call.
"""
import asyncio
import logging

import httpx

from app.config import get_settings
from app.fiction import to_fiction
from app.logutil import log_event

log = logging.getLogger("mailer")
SENDGRID_URL = "https://api.sendgrid.com/v3/mail/send"
SUBJECT = "StockLens Voice call summary"
TIMEOUT_S = 10.0
KINDS = {"alert": "Alert call", "briefing": "Morning briefing call", "outbound_test": "Test call",
         "owner_inbound": "Your call (PIN)", "inbound": "Demo call"}


def enabled() -> bool:
    s = get_settings()
    return bool(s.sendgrid_api_key and s.summary_email_to and s.summary_email_from)


def masked_address(addr: str) -> str | None:
    if not addr or "@" not in addr:
        return None
    name, domain = addr.split("@", 1)
    return f"{name[:1]}•••@{domain}"


def _length(seconds: float | None) -> str:
    if seconds is None:
        return "unknown length"
    seconds = int(round(seconds))
    return f"{seconds} s" if seconds < 60 else f"{seconds // 60} m {seconds % 60} s"


def change_line(kind: str, payload_json: str) -> str:
    import json
    from app.agent.confirm import pending_summary
    from app.agent.tools import alert_condition
    p = json.loads(payload_json)
    if kind == "create_alert":
        return "Saved an alert: " + alert_condition(p)
    if kind == "update_alert":
        return "Changed an alert: " + alert_condition(p)
    if kind == "delete_alert":
        return "Deleted an alert"
    text = pending_summary(kind, payload_json)
    return text[:1].upper() + text[1:]


def summary_text(info: dict) -> str:
    plural = lambda n, w: f"{n} {w}" + ("" if n == 1 else "s")   # noqa: E731
    head = [KINDS.get(info["mode"], "Call"), _length(info.get("seconds")), plural(info.get("turns") or 0, "turn"),
            plural(info.get("interrupts") or 0, "interruption")]
    if info.get("p50") is not None:
        head.append(f"first words typically {info['p50'] / 1000:.2f} s")
    lines = ["StockLens Voice call summary (simulated demo data, not investment advice)", "", " · ".join(head)]
    syms = list(dict.fromkeys(info.get("symbols") or []))
    lines.append("Stocks discussed: " + (", ".join(syms) if syms else "none"))
    changes = info.get("changes") or []
    lines.append("Changes saved:" if changes else "No changes were saved.")
    lines += ["- " + c for c in changes]
    lines += ["", "What was said on the call is not stored or sent."]
    return to_fiction("\n".join(lines))


async def post_sendgrid(key: str, sender: str, to: str, subject: str, text: str, transport=None) -> bool:
    body = {"personalizations": [{"to": [{"email": to}]}], "from": {"email": sender}, "subject": subject,
            "content": [{"type": "text/plain", "value": text}]}
    async with httpx.AsyncClient(timeout=TIMEOUT_S, transport=transport) as http:
        r = await http.post(SENDGRID_URL, json=body, headers={"Authorization": f"Bearer {key}"})
    if r.status_code >= 300:
        log.warning("sendgrid refused the email: HTTP %s", r.status_code)
        return False
    return True


async def send_email(to: str, subject: str, text: str) -> bool:
    s = get_settings()
    return await post_sendgrid(s.sendgrid_api_key, s.summary_email_from, to, subject, text)


async def send_call_summary(info: dict) -> bool:
    if not enabled():
        return False
    try:
        ok = await asyncio.wait_for(send_email(get_settings().summary_email_to, SUBJECT, summary_text(info)),
                                    TIMEOUT_S + 2)
    except Exception as e:  # noqa: BLE001 - email must never affect a call
        log.warning("summary email failed: %s", str(e)[:200])
        ok = False
    log_event(log, "summary_email", sent=ok, mode=info.get("mode"))
    return ok
