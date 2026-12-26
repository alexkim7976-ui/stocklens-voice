"""Request authentication: Twilio signatures (HTTP + WebSocket) and the admin token."""
import hmac
import ipaddress
import logging

from fastapi import Header, HTTPException, Request
from twilio.request_validator import RequestValidator

from app import db
from app.config import get_settings
from app.logutil import log_event
from app.privacy import keyed

log = logging.getLogger("security")
_SINGLE_FIELDS = ("From", "CallSid", "AccountSid", "ApplicationSid", "StirVerstat", "Digits", "AnsweredBy", "CallStatus")
ADMIN_FAILS = 20                # wrong tokens from one address...
ADMIN_FAIL_WINDOW_S = 15 * 60   # ...in this long, then it waits


def _validator() -> RequestValidator:
    return RequestValidator(get_settings().twilio_auth_token)


def public_url_for(request: Request) -> str:
    """Rebuild the exact URL Twilio signed.

    Behind Railway's proxy the app may see http:// or an internal host, so we never
    trust request.url's scheme/host; we use PUBLIC_BASE_URL + path + query instead.
    """
    url = get_settings().public_base_url + request.url.path
    if request.url.query:
        url += "?" + request.url.query
    return url


async def require_twilio_form(request: Request) -> dict:
    """FastAPI dependency: verify X-Twilio-Signature and return the form fields."""
    form = await request.form()
    if any(not isinstance(v, str) for _, v in form.multi_items()):      # Twilio never sends files
        raise HTTPException(status_code=403, detail="invalid signature")
    # A web page can add fields to a browser call's (signed) webhook. The ones we rely on may appear
    # once, so an added copy can't replace Twilio's own.
    if any(len(form.getlist(k)) > 1 for k in _SINGLE_FIELDS):
        raise HTTPException(status_code=403, detail="repeated field")
    if not get_settings().skip_twilio_signature:
        signature = request.headers.get("X-Twilio-Signature", "")
        # Pass Starlette's FormData itself: it has getlist(), so the SDK keeps repeated
        # keys intact when it rebuilds the signed string.
        if not _validator().validate(public_url_for(request), form, signature):
            raise HTTPException(status_code=403, detail="invalid signature")
    return {k: str(v) for k, v in form.items()}


def visitor_key(request: Request, prefix: str) -> str:
    """One web visitor, as a keyed hash. Railway's proxy sets X-Real-IP (a client can't). A home
    network owns a whole IPv6 /64, so that counts as one visitor."""
    ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "unknown")
    try:
        addr = ipaddress.ip_address(ip)
        if addr.version == 6 and addr.ipv4_mapped is None:
            ip = str(ipaddress.ip_network(f"{addr}/64", strict=False))
    except ValueError:
        pass
    return keyed(prefix, ip)


def websocket_signature_ok(signature: str) -> bool:
    """ConversationRelay signs the WebSocket upgrade with the exact wss:// URL from the TwiML,
    with no body params. The header arrives lowercase: x-twilio-signature."""
    settings = get_settings()
    if settings.skip_twilio_signature:
        return True
    return _validator().validate(settings.ws_url, {}, signature or "")


async def require_admin(request: Request, authorization: str = Header(default="")) -> None:
    key = visitor_key(request, "admin:fail")
    if authorization and await db.rate_count(key, ADMIN_FAIL_WINDOW_S) >= ADMIN_FAILS:
        raise HTTPException(status_code=429, detail="too many wrong tokens; try again in 15 minutes")
    expected = "Bearer " + get_settings().admin_token
    if not hmac.compare_digest(authorization.encode(), expected.encode()):
        if authorization:                      # a missing token is not a guess
            log_event(log, "admin_token_rejected")
            if not await db.rate_allow(key, ADMIN_FAILS, ADMIN_FAIL_WINDOW_S):     # counted atomically
                raise HTTPException(status_code=429, detail="too many wrong tokens; try again in 15 minutes")
        raise HTTPException(status_code=401, detail="unauthorized")
