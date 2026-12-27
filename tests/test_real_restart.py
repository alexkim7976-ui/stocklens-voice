"""N6 with real processes: a server is stopped in the middle of a call, the way a deploy or a crash stops it,
and the next one goes on with the call from the database."""
import asyncio
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time

import httpx
import pytest
import websockets
from twilio.request_validator import RequestValidator

ACCOUNT, TOKEN, SID = "AC" + "0" * 32, "test_auth_token_123", "CA" + "7" * 32
SERVER = """
import sys
from tests.conftest import FakeLLM          # sets a test environment, never the real .env
import os
os.environ['DB_PATH'], os.environ['PUBLIC_BASE_URL'], port = sys.argv[1], sys.argv[2], int(sys.argv[3])
import uvicorn
from types import SimpleNamespace
from app.main import create_app
app = create_app()
app.state.llm, app.state.twilio = FakeLLM(['Fine.']), SimpleNamespace()
uvicorn.run(app, host='127.0.0.1', port=port, log_level='warning')
"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.parametrize("how", [signal.SIGTERM, signal.SIGKILL])
def test_the_call_survives_a_new_server(tmp_path, how):
    port, path = free_port(), str(tmp_path / "calls.db")
    base = f"http://127.0.0.1:{port}"
    signer = RequestValidator(TOKEN)
    running = []

    def start():
        p = subprocess.Popen([sys.executable, "-c", SERVER, path, base, str(port)], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, cwd=os.getcwd())
        running.append(p)
        end = time.time() + 20
        while time.time() < end:
            try:
                if httpx.get(base + "/readyz", timeout=1).status_code == 200:
                    return p
            except httpx.HTTPError:
                time.sleep(0.1)
        raise AssertionError("the server did not start")

    async def connect(**setup):
        url = f"ws://127.0.0.1:{port}/ws"
        w = await websockets.connect(url, additional_headers={"x-twilio-signature": signer.compute_signature(url, {})})
        await w.send(json.dumps({"type": "setup", "callSid": SID, "accountSid": ACCOUNT, "from": "+12025550111", **setup}))
        return w

    async def reply(w):
        out = ""
        while True:
            m = json.loads(await asyncio.wait_for(w.recv(), 5))
            out += m.get("token", "")
            if m.get("last"):
                return out.strip()

    async def say(w, text):
        await w.send(json.dumps({"type": "prompt", "voicePrompt": text, "last": True}))
        return await reply(w)

    async def go():
        first = start()
        form = {"CallSid": SID, "AccountSid": ACCOUNT, "From": "+12025550111"}
        url = base + "/voice/incoming"
        r = httpx.post(url, data=form, headers={"X-Twilio-Signature": signer.compute_signature(url, form)})
        assert "applicationReconnect" in r.text
        w = await connect()
        assert await say(w, "How is Tesla?") == "Fine."
        t = time.time()
        first.send_signal(how)
        first.wait(10)
        assert time.time() - t < 5                              # an open call must not hold up a deploy
        with pytest.raises(websockets.ConnectionClosed) as e:
            await reply(w)
        code = e.value.rcvd.code if e.value.rcvd else 1006
        assert code == (1012 if how == signal.SIGTERM else 1006)          # both are codes Twilio comes back after
        start()
        w = await connect(connectionType="reconnect", reconnectAttempt=1)
        a = await reply(w)
        assert a.startswith("Sorry, we got cut off for a moment.") and "Tesla" in a
        assert await say(w, "And now?") == "Fine."
        await w.close()
        for _ in range(50):
            row = sqlite3.connect(path).execute("SELECT ended_at, live_symbols FROM calls").fetchone()
            if row[0] is not None:
                break
            await asyncio.sleep(0.05)
        assert row[0] is not None and row[1] is None
    try:
        asyncio.run(go())
    finally:
        for p in running:
            p.kill()
            p.wait(10)
