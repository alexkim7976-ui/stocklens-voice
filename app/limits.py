"""The first thing every HTTP request meets.

- Requests are small here (Twilio's forms, a line of JSON), so a big body is refused before
  anything reads it. FastAPI parses a body before it checks a token or a signature; without this,
  a stranger could fill the server's memory or disk without signing in.
- A body that trickles in is cut off, so slow senders can't hold connections open.
- A request that breaks gets a short answer without the reason.
- Every response gets the headers that belong on all of them.
"""
import asyncio
import logging

from starlette.responses import JSONResponse

from app.config import get_settings
from app.logutil import survived

log = logging.getLogger("requests")
MAX_BODY_BYTES = 64 * 1024
BODY_TIMEOUT_S = 10.0


class RequestGuard:
    def __init__(self, app, max_body: int = MAX_BODY_BYTES, body_timeout_s: float = BODY_TIMEOUT_S):
        self.app, self.max_body, self.body_timeout_s = app, max_body, body_timeout_s

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                have = {k.lower() for k, _ in headers}
                if b"x-content-type-options" not in have:
                    headers.append((b"x-content-type-options", b"nosniff"))
                if get_settings().public_base_url.startswith("https://"):
                    headers.append((b"strict-transport-security", b"max-age=31536000"))
                message = {**message, "headers": headers}
            await send(message)

        async def refuse(status: int, why: str):
            await JSONResponse({"detail": why}, status_code=status, headers={"Connection": "close"})(
                scope, receive, send_with_headers)

        declared = next((v for k, v in scope["headers"] if k.lower() == b"content-length"), b"")
        if declared.isdigit() and int(declared) > self.max_body:
            await refuse(413, "request too large")
            return
        body, more = b"", True
        try:
            async with asyncio.timeout(self.body_timeout_s):
                while more:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    body += message.get("body", b"")
                    more = message.get("more_body", False)
                    if len(body) > self.max_body:
                        await refuse(413, "request too large")
                        return
        except TimeoutError:
            await refuse(408, "request took too long")
            return

        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        started = False

        async def noting(message):
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send_with_headers(message)
        try:
            await self.app(scope, replay, noting)
        except Exception as e:  # noqa: BLE001 - the page learns that it failed, and nobody learns why
            log.warning("request failed path=%s err=%s", scope["path"][:60], survived(e))
            if started:
                raise
            await refuse(503, "not available right now; please try again in a minute")
