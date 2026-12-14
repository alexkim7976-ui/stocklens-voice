"""Request authentication: Twilio signatures (HTTP + WebSocket) and the admin token."""
import hmac

from fastapi import Header, HTTPException, Request
from twilio.request_validator import RequestValidator

from app.config import get_settings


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
    if not get_settings().skip_twilio_signature:
        signature = request.headers.get("X-Twilio-Signature", "")
        # Pass Starlette's FormData itself: it has getlist(), so the SDK keeps repeated
        # keys intact when it rebuilds the signed string.
        if not _validator().validate(public_url_for(request), form, signature):
            raise HTTPException(status_code=403, detail="invalid signature")
    return {k: str(v) for k, v in form.items()}


def websocket_signature_ok(signature: str) -> bool:
    """ConversationRelay signs the WebSocket upgrade with the exact wss:// URL from the TwiML,
    with no body params. The header arrives lowercase: x-twilio-signature."""
    settings = get_settings()
    if settings.skip_twilio_signature:
        return True
    return _validator().validate(settings.ws_url, {}, signature or "")


def require_admin(authorization: str = Header(default="")) -> None:
    expected = "Bearer " + get_settings().admin_token
    if not hmac.compare_digest(authorization.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="unauthorized")
