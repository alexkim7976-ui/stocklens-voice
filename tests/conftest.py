import asyncio
import faulthandler
import os
import sys
import tempfile
from types import SimpleNamespace

import pytest

_tmp = tempfile.mkdtemp()
os.environ.update({
    "DYNAMIC_HINTS": "false",               # one more message after many replies: only its own tests (test_hints.py) want it
    "ENV": "dev",
    "PUBLIC_BASE_URL": "https://example.test",
    "TWILIO_ACCOUNT_SID": "AC" + "0" * 32,
    "TWILIO_AUTH_TOKEN": "test_auth_token_123",
    "TWILIO_NUMBER": "+12025550100",
    "GEMINI_API_KEY": "test",
    "GEMINI_MODEL": "test-model",
    "GEMINI_FALLBACK_MODEL": "",
    "OWNER_PHONE": "+12025550123",
    "ADMIN_TOKEN": "a" * 32,
    "DB_PATH": os.path.join(_tmp, "test.db"),
    "SKIP_TWILIO_SIGNATURE": "false",
    "WATCHER_ENABLED": "false",   # tests run the watcher by hand
})

from fastapi.testclient import TestClient  # noqa: E402
from twilio.request_validator import RequestValidator  # noqa: E402

from app import db  # noqa: E402
from app.config import Settings, get_settings  # noqa: E402

Settings.model_config["env_file"] = None      # never the real .env (see test_isolation.py)

from app import live, logutil  # noqa: E402
from app.main import create_app  # noqa: E402
from app.voice.session import SESSIONS  # noqa: E402
from app.voice.ws import ACTIVE  # noqa: E402
from app.worker.alert_watcher import OWNER_ON_LINE, USERS_ON_LINE  # noqa: E402

ACCOUNT = os.environ["TWILIO_ACCOUNT_SID"]


def todays(symbol: str) -> tuple[str, str]:
    """Today's simulated move, as a model writes it and as it is said: a made-up number would be corrected."""
    from app.market.mock import MockMarket
    pct = MockMarket().quote(symbol).change_pct
    way, n = "up" if pct > 0 else "down", f"{abs(pct):.1f}"
    return f"{way} {n}%", f"{way} {float(n):g} percent"


class FakeLLM:
    """Yields scripted chunks with an optional delay between them."""

    def __init__(self, chunks=None, delay=0.0):
        self.chunks = chunks or ["Hello ", "**there**! ", "See https://x.example ", "now."]
        self.delay = delay
        self.calls = []

    async def stream(self, system, history, run_tool=None):
        self.calls.append([(t.role, t.text) for t in history])
        for c in self.chunks:
            if self.delay:
                await asyncio.sleep(self.delay)
            yield c


class FakeCalls:
    def __init__(self):
        self.created = []

    def create(self, **kwargs):
        self.created.append(kwargs)
        return SimpleNamespace(sid="CA" + f"{len(self.created):032d}")


@pytest.fixture(autouse=True)
def nothing_broke(request):
    """A call survives an error of ours, so a test would no longer see it. Here it still fails the test, unless the
    test breaks something itself (@pytest.mark.breaks)."""
    logutil.TROUBLE.clear()
    yield
    if request.node.get_closest_marker("breaks") is None:
        assert not logutil.TROUBLE, f"something broke on the way: {list(logutil.TROUBLE)}"


@pytest.fixture
def app():
    get_settings.cache_clear()
    for left in (SESSIONS, ACTIVE, live.CALLS, OWNER_ON_LINE, USERS_ON_LINE):
        left.clear()                          # calls of an earlier test, whose server is gone
    a = create_app()
    a.state.llm = FakeLLM()
    a.state.twilio = SimpleNamespace(calls=FakeCalls())
    return a


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c
        # pytest switches its own hang guard off once a test has failed, and a failed test may have left a socket open.
        faulthandler.dump_traceback_later(60, exit=True, file=sys.__stderr__)
    faulthandler.cancel_dump_traceback_later()
    asyncio.run(db.run(lambda conn: (conn.execute("DELETE FROM market_overrides"),        # a demo's move lasts half an hour, a test doesn't
                                     conn.execute("UPDATE calls SET ended_at=created_at WHERE ended_at IS NULL"))))    # and its calls are over


def sign(url: str, params: dict) -> str:
    return RequestValidator(os.environ["TWILIO_AUTH_TOKEN"]).compute_signature(url, params)


def post_signed(client, path: str, params: dict, query: str = ""):
    url = "https://example.test" + path + (("?" + query) if query else "")
    return client.post(path + (("?" + query) if query else ""), data=params,
                       headers={"X-Twilio-Signature": sign(url, params)})


@pytest.fixture
def owner_alert(client, app):
    """A clean slate with one owner alert: NVDA down 5% or more."""
    async def go():
        def q(conn):
            with db.tx(conn):
                conn.execute("UPDATE alerts SET status='deleted'")
                conn.execute("DELETE FROM market_overrides")
                conn.execute("DELETE FROM callbacks")                      # "call me back" from another test
                conn.execute("DELETE FROM rate_events WHERE key='outbound:global'")   # daily cap is shared
        await db.run(q)
        uid = await db.owner_user("+12025550123")

        def ins(conn):
            with db.tx(conn):
                return conn.execute("INSERT INTO alerts (user_id, symbol, direction, threshold_pct, created_at, "
                                    "updated_at) VALUES (?, 'NVDA', 'down', 5, 1, 1)", (uid,)).lastrowid
        return await db.run(ins)
    return asyncio.run(go())


def hang_up(ws, done=lambda: False, timeout_s: float = 2.0):
    """End a test call the way Twilio does: close the socket, then wait (still inside the
    websocket block) until `done()` or the timeout, so the server's normal call-end path runs.
    Leaving the block without this cancels the server task instead."""
    import time
    ws.close()
    end = time.monotonic() + timeout_s
    while time.monotonic() < end and not done():
        time.sleep(0.02)


@pytest.fixture(autouse=True)
def same_day(monkeypatch):
    """An alert may ring again on the next day. "Eleven minutes later" in a test must not become the next day because
    the test happened to run just before midnight in New York (GitHub did, on December 29)."""
    import time as clock

    from app.worker import alert_watcher
    began, real = clock.time(), alert_watcher.day_start
    monkeypatch.setattr(alert_watcher, "day_start", lambda now, tz: real(began if abs(now - began) < 12 * 3600 else now, tz))
