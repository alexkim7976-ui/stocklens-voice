"""The first page of the site: what StockLens Voice is, the number to call, and how it works. No script,
no cookies and nothing about callers."""
import secrets
from pathlib import Path

import phonenumbers
from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.config import get_settings
from app.fiction import to_fiction

router = APIRouter()
PAGE = (Path(__file__).parent / "landing.html").read_text(encoding="utf-8")
WEB_CALL = '<a class="button quiet" href="/call">Call from this browser</a>'


@router.get("/", response_class=HTMLResponse)
async def index():
    s, nonce = get_settings(), secrets.token_urlsafe(16)
    spoken = phonenumbers.format_number(phonenumbers.parse(s.twilio_number, None),
                                        phonenumbers.PhoneNumberFormat.INTERNATIONAL)
    page = (to_fiction(PAGE).replace("__NONCE__", nonce).replace("__TEL__", s.twilio_number)
            .replace("__NUMBER__", spoken).replace("__WEB_CALL__", WEB_CALL if s.web_call_enabled else ""))
    return HTMLResponse(page, headers={
        "Content-Security-Policy": f"default-src 'none'; style-src 'nonce-{nonce}'; base-uri 'none'; "
                                   "form-action 'none'; frame-ancestors 'none'",
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"})
