"""Preflight: verify the live setup before the first real phone call.

Read-only. It asks the deployed server and the Twilio API whether everything a call needs
is in place, and says exactly what to fix. It never prints secrets: Twilio errors are
reported by type and code only.
"""
from dataclasses import dataclass

MIN_BALANCE_USD = 5.0


@dataclass
class Check:
    name: str
    status: str        # "pass" | "fail" | "manual"
    detail: str


def _error(e: Exception) -> str:
    code = getattr(e, "code", None)
    status = getattr(e, "status", None)
    parts = [type(e).__name__] + [f"{k} {v}" for k, v in (("HTTP", status), ("code", code)) if v]
    return ", ".join(parts)


def run_checks(base_url: str, twilio_number: str, owner_phone: str, client, get,
               min_balance: float = MIN_BALANCE_USD) -> list[Check]:
    base = base_url.rstrip("/")
    want_url = f"{base}/voice/incoming"
    out: list[Check] = []

    # 1. the deployed server answers and its database is ready
    try:
        r = get(f"{base}/readyz", timeout=10)
        ok = r.status_code == 200 and r.json().get("db") is True
        out.append(Check("server", "pass" if ok else "fail",
                         "server and database ready" if ok else
                         f"/readyz returned HTTP {r.status_code}; check the Railway deploy logs"))
    except Exception as e:
        out.append(Check("server", "fail", f"could not reach {base}/readyz ({_error(e)})"))

    # 2. the number belongs to this Twilio account
    num = None
    try:
        found = client.incoming_phone_numbers.list(phone_number=twilio_number, limit=20)
        num = found[0] if found else None
        out.append(Check("number_owned", "pass" if num else "fail",
                         f"{twilio_number} is on this account" if num else
                         f"{twilio_number} is not a number on this Twilio account; buy one, then set "
                         "TWILIO_NUMBER in Railway"))
    except Exception as e:
        out.append(Check("number_owned", "fail", f"Twilio API error ({_error(e)}); check SID and token"))

    # 3-5. what Twilio does when that number is called
    if num is None:
        for name in ("voice_capable", "webhook_url", "webhook_method"):
            out.append(Check(name, "fail", "skipped: the number was not found on this account"))
    else:
        voice = bool((num.capabilities or {}).get("voice"))
        out.append(Check("voice_capable", "pass" if voice else "fail",
                         "number supports voice" if voice else "this number can't take calls; buy a Voice number"))
        url = (num.voice_url or "").strip()
        out.append(Check("webhook_url", "pass" if url == want_url else "fail",
                         "webhook points at the server" if url == want_url else
                         f"'A call comes in' is {url or 'empty'!r}; set it to {want_url}"))
        method = (num.voice_method or "").upper()
        out.append(Check("webhook_method", "pass" if method == "POST" else "fail",
                         "webhook uses POST" if method == "POST" else f"webhook uses {method or 'nothing'}; set it to HTTP POST"))

    # 6. TWILIO_NUMBER is the Twilio number, not the owner's own phone
    personal = twilio_number == owner_phone
    out.append(Check("not_personal_number", "fail" if personal else "pass",
                     "TWILIO_NUMBER still equals OWNER_PHONE (your own phone); put the Twilio number in Railway"
                     if personal else "TWILIO_NUMBER is not your own phone"))

    # 7. enough credit for testing and judging
    try:
        bal = client.api.v2010.account.balance.fetch()
        amount = float(bal.balance)
        ok = amount >= min_balance
        out.append(Check("balance", "pass" if ok else "fail",
                         f"balance {bal.balance} {bal.currency}" if ok else
                         f"balance {bal.balance} {bal.currency} is below {min_balance:.2f}; top up before testing"))
    except Exception as e:
        out.append(Check("balance", "fail", f"could not read the balance ({_error(e)})"))

    # no API for these: confirm by hand in the Twilio Console
    out.append(Check("ai_addendum", "manual",
                     "Voice > Settings > General > Privacy & Security: AI/ML Features Addendum is ON "
                     "(otherwise ConversationRelay fails with error 95250)"))
    out.append(Check("geo_permissions", "manual", "Voice > Settings > Geo permissions: only the United States is on"))
    return out


def report(checks: list[Check]) -> tuple[str, int]:
    """Human-readable lines and an exit code: 1 if any check failed (manual ones don't count)."""
    label = {"pass": "PASS", "fail": "FAIL", "manual": "MANUAL"}
    lines = [f"{label[c.status]}  {c.name}: {c.detail}" for c in checks]
    n = {s: sum(c.status == s for c in checks) for s in label}
    lines.append(f"\n{n['pass']} passed, {n['fail']} to fix, {n['manual']} to check by hand in the Twilio Console")
    return "\n".join(lines), 1 if n["fail"] else 0
