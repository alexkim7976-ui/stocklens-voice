"""Check the live setup before the first real call. Read-only; prints no secrets.

    TWILIO_NUMBER=+1XXXXXXXXXX python scripts/preflight.py

TWILIO_NUMBER is the number you bought (the same value you put in Railway).
TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and OWNER_PHONE are read from the environment,
or from the local .env file. PUBLIC_BASE_URL defaults to the deployed Railway URL.
Exit code 0 means every automatic check passed.
"""
import os
import sys

import httpx
from twilio.rest import Client

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.preflight import report, run_checks  # noqa: E402

DEFAULT_BASE = "https://stocklens-voice-production.up.railway.app"


def setting(name: str, use_dotenv: bool = True) -> str:
    value = os.environ.get(name, "")
    if not value and use_dotenv and os.path.exists(".env"):
        for line in open(".env"):
            if line.startswith(name + "="):
                value = line.split("=", 1)[1].split("#")[0].strip().strip('"').strip("'")
    return value


def main() -> int:
    sid, token = setting("TWILIO_ACCOUNT_SID"), setting("TWILIO_AUTH_TOKEN")
    number, owner = setting("TWILIO_NUMBER", use_dotenv=False), setting("OWNER_PHONE")
    base = setting("PUBLIC_BASE_URL", use_dotenv=False) or DEFAULT_BASE   # local .env may say localhost
    missing = [n for n, v in (("TWILIO_ACCOUNT_SID", sid), ("TWILIO_AUTH_TOKEN", token),
                              ("TWILIO_NUMBER", number), ("OWNER_PHONE", owner)) if not v]
    if missing:
        print("Missing: " + ", ".join(missing))
        return 2
    print(f"Checking {base} and Twilio number {number}\n")
    text, code = report(run_checks(base_url=base, twilio_number=number, owner_phone=owner,
                                   client=Client(sid, token), get=httpx.get))
    print(text)
    return code


if __name__ == "__main__":
    sys.exit(main())
