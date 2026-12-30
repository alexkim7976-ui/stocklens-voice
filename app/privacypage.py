"""The public privacy page: what happens to a caller's voice and number, in plain words. Keep it
true: every sentence here describes code (app/privacy.py, app/db.py purge_old, app/live.py)."""
import secrets

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.config import get_settings

router = APIRouter()


@router.get("/privacy", response_class=HTMLResponse)
async def privacy():
    s, nonce = get_settings(), secrets.token_urlsafe(16)
    items = [
        ("You are talking to an AI", "StockLens Voice is a computer program. All market data is simulated, and nothing it says is investment advice."),
        ("Your voice and words", "Twilio carries the call and turns speech into text. That text goes to Google's Gemini model, which writes the answer, sometimes while you are still talking. "
                                 "After \"hold on\", Twilio still hears the line, but this app sends nothing to Gemini until you are back. "
                                 "When you practice a scam call, your answers are not sent to Gemini, shown or kept, and neither is how you did. "
                                 "Both companies handle it under their own terms. This app keeps no recording and no transcript. If you call from the browser page, it shows you your own call as text while the call lasts, and nobody else can see it. Please don't share private information."),
        ("Your phone number", "Twilio sees it, as with any call. This app uses it to count calls per day, stored as a one-way code instead of the number. "
                              "When we call a phone, the time is kept for two days under the same kind of code, so that \"did you just call me?\" has a true answer. "
                              "If a call drops, the stocks you asked about are kept under that code for a few minutes. During a call they are kept with the call, so it can go on after a break."),
        ("Alert calls", f"Your number is stored only if you type the code we text you, for at most {s.guest_alert_days} days. "
                        "Press 9 on an alert call, or say \"stop calling me\", and it is deleted at once with its alerts and safe words (two random words that prove our calls are real). With your number we also keep whether you want slow speech and when we last talked; both go with it. We keep a one-way code for 30 days so we remember not to call."),
        ("Call records", f"Times, lengths, counts and the alerts or demo holdings you saved are kept for {s.data_retention_days} days, without your number."),
        ("Questions", "Open an issue at github.com/alexkim7976-ui/stocklens-voice."),
    ]
    body = "".join(f"<h2>{t}</h2><p>{p}</p>" for t, p in items)
    return HTMLResponse(f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>StockLens Voice privacy</title>
<style nonce="{nonce}">
:root {{ color-scheme: light dark; --page:#f6f6f4; --text:#191919; }}
@media (prefers-color-scheme: dark) {{ :root {{ --page:#101010; --text:#efefef; }} }}
body {{ margin:0; background:var(--page); color:var(--text); font:16px/1.6 system-ui,-apple-system,sans-serif; }}
main {{ max-width:600px; margin:0 auto; padding:32px 16px 48px; }} h1 {{ font-size:24px; }} h2 {{ font-size:17px; margin:24px 0 4px; }} p {{ margin:0; }}
</style></head><body><main><h1>Privacy</h1>{body}</main></body></html>""", headers={
        "Content-Security-Policy": f"default-src 'none'; style-src 'nonce-{nonce}'; base-uri 'none'; frame-ancestors 'none'",
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
