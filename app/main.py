"""StockLens Voice: FastAPI entry point."""
import asyncio
import contextlib
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse, PlainTextResponse
from twilio.rest import Client

from app import db
from app.agent.llm import GeminiLLM
from app.agent.tools import declarations
from app import dashboard, privacypage, status, webcall
from app.config import get_settings
from app.limits import RequestGuard
from app.logutil import setup_logging
from app.voice import routes as voice_routes
from app.voice import ws as voice_ws
from app.worker import alert_watcher


def twilio_client(s) -> Client:
    """With an API key when there is one: unlike the account's auth token it can be revoked on its
    own and can't manage the account. The auth token stays for checking Twilio's signatures."""
    if s.twilio_api_key_sid and s.twilio_api_key_secret:
        return Client(s.twilio_api_key_sid, s.twilio_api_key_secret, s.twilio_account_sid)
    return Client(s.twilio_account_sid, s.twilio_auth_token)


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    s = get_settings()          # fails fast if configuration is missing or unsafe
    db.migrate()
    if not hasattr(app.state, "llm"):
        app.state.llm = GeminiLLM(declarations())
    if not hasattr(app.state, "twilio"):
        app.state.twilio = twilio_client(s)
    watcher = asyncio.create_task(alert_watcher.run_forever(app)) if s.watcher_enabled else None
    yield
    if watcher is not None:
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher


def create_app() -> FastAPI:
    app = FastAPI(title="StockLens Voice", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.include_router(voice_routes.router)
    app.include_router(voice_ws.router)
    app.include_router(dashboard.router)
    app.include_router(status.router)
    app.include_router(webcall.router)
    app.include_router(privacypage.router)
    app.add_middleware(RequestGuard)

    @app.get("/", response_class=PlainTextResponse)
    async def index():
        return "StockLens Voice is running. Call the demo number to try it."

    @app.get("/livez")
    async def livez():
        return {"ok": True}

    @app.get("/version")
    async def version():
        """Which commit is running (Railway sets RAILWAY_GIT_COMMIT_SHA). Not secret: the repo is public."""
        return {"commit": status.commit(), "started_at": status.STARTED_AT}

    @app.get("/readyz")
    async def readyz():
        try:
            ok = await db.ping()
        except Exception:
            ok = False
        return JSONResponse({"db": ok}, status_code=200 if ok else 503)

    return app


app = create_app()
