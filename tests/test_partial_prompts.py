"""F9: faster first words. With partialPrompts on, Twilio sends the words while the caller is
still talking. The server starts the read-only lookups then, and the final prompt reuses them.
Written before the code."""
import asyncio
import time

import pytest

from app import db
from app.agent import router
from app.config import get_settings
from app.voice import session as session_mod
from app.voice.session import CallSession
from app.voice.twiml import relay_twiml
from tests.conftest import FakeLLM


class Sock:
    def __init__(self):
        self.sent = []

    async def send_json(self, m):
        self.sent.append(m)


@pytest.fixture
def counted(monkeypatch, client):
    runs = []
    real = router.run_tool

    async def counting(ctx, name, args):
        runs.append((name, dict(args)))
        return await real(ctx, name, args)
    monkeypatch.setattr(router, "run_tool", counting)
    return runs


async def make_session():
    uid = await db.guest_user("CApart" + str(time.time_ns()))
    return CallSession(Sock(), "CApart", "inbound", FakeLLM(["Okay."]), user_id=uid)


def test_twiml_asks_for_partial_prompts(client, monkeypatch):
    assert 'partialPrompts="true"' in relay_twiml("Hi", {})
    monkeypatch.setattr(get_settings(), "partial_prompts", False)
    assert "partialPrompts" not in relay_twiml("Hi", {})


def test_partial_words_start_the_lookup_and_the_final_prompt_reuses_it(counted):
    async def go():
        s = await make_session()
        writer = asyncio.create_task(s.writer())
        await s.on_partial("How is Nvidia")
        await asyncio.sleep(0.05)
        assert s.turns == 0 and s.generation == 0                   # not a turn, nothing interrupted
        await s.on_prompt("How is Nvidia doing today?")
        await s.task
        await s.close()
        await writer
        return s
    s = asyncio.run(go())
    assert counted.count(("get_quote", {"symbol": "NVDA"})) == 1
    assert s.metrics()["prefetch_hits"] == 1


def test_a_different_final_question_does_not_use_the_guess(counted):
    async def go():
        s = await make_session()
        writer = asyncio.create_task(s.writer())
        await s.on_partial("How is Nvidia")
        await asyncio.sleep(0.05)
        await s.on_prompt("Actually, how is Apple doing?")
        await s.task
        await s.close()
        await writer
        return s
    s = asyncio.run(go())
    assert ("get_quote", {"symbol": "AAPL"}) in counted and s.metrics()["prefetch_hits"] == 0


def test_old_guesses_expire(counted, monkeypatch):
    monkeypatch.setattr(session_mod, "PARTIAL_TTL_S", 0.0)

    async def go():
        s = await make_session()
        writer = asyncio.create_task(s.writer())
        await s.on_partial("How is Nvidia")
        await asyncio.sleep(0.05)
        await s.on_prompt("How is Nvidia doing?")
        await s.task
        await s.close()
        await writer
        return s
    s = asyncio.run(go())
    assert counted.count(("get_quote", {"symbol": "NVDA"})) == 2 and s.metrics()["prefetch_hits"] == 0


def test_partials_without_a_stock_or_after_the_end_do_nothing(counted):
    async def go():
        s = await make_session()
        await s.on_partial("um so")
        s.ending = True
        await s.on_partial("How is Nvidia")
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert counted == []


def test_ws_passes_partials_to_the_session(client, app, monkeypatch):
    import json
    from tests.conftest import ACCOUNT, post_signed, sign
    seen = []

    async def on_partial(self, text):
        seen.append(text)
    monkeypatch.setattr(CallSession, "on_partial", on_partial)
    post_signed(client, "/voice/incoming", {"CallSid": "CApart9", "AccountSid": ACCOUNT, "From": "+12025550143"})
    with client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})}) as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": "CApart9", "accountSid": ACCOUNT}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "How is Nv", "last": False}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "How is Nvidia?", "last": True}))
        while not ws.receive_json().get("last"):
            pass
    assert seen == ["How is Nv"]
