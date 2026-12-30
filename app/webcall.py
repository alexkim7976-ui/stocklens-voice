"""Call from the browser with the Twilio Voice SDK, so nobody needs an international call to try
the demo. Off unless TWILIO_API_KEY_SID, TWILIO_API_KEY_SECRET and TWILIO_TWIML_APP_SID are set.

The page is public, so the token it hands out is short (10 minutes), can only place a call to
this project's own TwiML App (never to a phone number), and is limited per visitor and per day.
A browser call then arrives at /voice/incoming like any other guest call.
"""
import secrets
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from twilio.jwt.access_token import AccessToken
from twilio.jwt.access_token.grants import VoiceGrant

from app import db, live
from app.config import get_settings
from app.fiction import to_fiction
from app.security import visitor_key

router = APIRouter()
HERE = Path(__file__).parent
PAGE = (HERE / "call.html").read_text(encoding="utf-8")
SDK = HERE / "static" / "twilio-voice-2.19.2.min.js"     # vendored: Twilio no longer hosts it on a CDN
TOKEN_TTL_S = 600
MODEL = "Google's Gemini"            # who gets the words: filled in after made-up names, so it is always true
DAY = 86_400


@router.post("/call/token")
async def token(request: Request):
    s = get_settings()
    if not s.web_call_enabled:
        raise HTTPException(status_code=503, detail="browser calls are not switched on")
    # Browsers say which site a request comes from. Someone else's page could otherwise make its
    # visitors spend the day's browser calls.
    if request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        raise HTTPException(status_code=403, detail="open this site's own page to call")
    if not (await db.rate_allow(visitor_key(request, "web:visitor"), s.web_calls_per_visitor_per_day, DAY)
            and await db.rate_allow("web:global", s.web_calls_per_day, DAY)):
        raise HTTPException(status_code=429, detail="the daily limit for browser calls has been reached")
    identity = "web-" + secrets.token_hex(8)
    t = AccessToken(s.twilio_account_sid, s.twilio_api_key_sid, s.twilio_api_key_secret,
                    identity=identity, ttl=TOKEN_TTL_S)
    t.add_grant(VoiceGrant(outgoing_application_sid=s.twilio_twiml_app_sid))
    return JSONResponse({"token": t.to_jwt(), "captions": live.captions_key(identity)},
                        headers={"Cache-Control": "no-store"})


@router.get("/call/captions")
async def captions(request: Request):
    """The visitor's own call as text, while it lasts. The key travels in a header, so it is never in
    an address or a log. A wrong key looks the same as a call that hasn't started."""
    return JSONResponse(live.for_page(request.headers.get("x-captions-key", "")[:200]),
                        headers={"Cache-Control": "no-store"})


@router.get("/call/twilio-voice.min.js")
async def sdk():
    return FileResponse(SDK, media_type="text/javascript", headers={"Cache-Control": "public, max-age=86400"})


@router.get("/call", response_class=HTMLResponse)
async def page():
    nonce = secrets.token_urlsafe(16)
    twilio = "https://eventgw.twilio.com https://media.twiliocdn.com https://sdk.twilio.com"
    body = to_fiction(PAGE).replace("__NONCE__", nonce).replace("__MODEL__", MODEL).replace("__DAYS__", str(get_settings().data_retention_days)).replace("__ENABLED__", "yes" if get_settings().web_call_enabled else "no")
    return HTMLResponse(body, headers={
        "Content-Security-Policy": (
            f"default-src 'none'; script-src 'self' 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            f"connect-src 'self' {twilio} wss://voice-js.roaming.twilio.com; "
            "media-src mediastream: blob: https://media.twiliocdn.com https://sdk.twilio.com; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
        "Permissions-Policy": "microphone=(self)", "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"})
