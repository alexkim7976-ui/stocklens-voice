"""Fewer model round trips on common turns, and a warm model connection. Written before the code.

Each avoided round trip is one model call the caller doesn't wait for. Nothing here loosens
consent: the server-side yes/no only accepts chains of phrases it already accepted one by one."""
import asyncio
import json
import os
import sys
from types import SimpleNamespace as N

import pytest

from app import db
from app.agent.confirm import classify
from app.agent.router import plan
from app.voice.session import CallSession
from tests.conftest import ACCOUNT, sign

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))


# ---------- 1. compound yes / no answered by the server ----------

@pytest.mark.parametrize("said, want", [
    ("No, never mind.", "no"), ("no thanks, cancel it", "no"), ("Um, no thanks", "no"), ("Nope. Forget it.", "no"),
    ("Yes please, save it", "yes"), ("Sure, go ahead", "yes"), ("Oh, yes please", "yes"), ("Okay, do it. Thanks", "yes"),
    ("yes no", None), ("no, save it", None), ("Yes, tell me about Apple", None), ("no but make it 8 percent", None),
    ("yes yes yes yes yes yes yes yes yes", None), ("never", None), ("please", "yes"), ("thanks", None), ("", None),
    ("Yes?", "yes"), ("Yes please, save it?", None), ("no wait yes", None), ("don't cancel", None),
])
def test_chained_yes_no_phrases(said, want):
    assert classify(said) == want


class Proposer:
    def __init__(self):
        self.systems, self.heard = [], []

    async def stream(self, system, history, run_tool=None):
        self.systems.append(system)
        self.heard.append(history[-1].text)
        if "alert me" in history[-1].text.lower():
            await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
            yield "Should I save that?"
        elif "offer" in history[-1].text.lower():
            yield "Nvidia is up. Want the headlines or the market comparison?"
        else:
            yield "Okay."


class Sock:
    async def send_json(self, payload):
        pass


async def _session(sid, llm, recent=None):
    uid = await db.guest_user(sid)
    s = CallSession(Sock(), sid, "inbound", llm, user_id=uid, recent_symbols=recent)
    return s, uid, asyncio.create_task(s.writer())


async def _turn(s, text):
    await s.on_prompt(text)
    await s.task


def test_no_never_mind_cancels_without_a_model_round_trip(client):
    async def go():
        llm = Proposer()
        s, uid, w = await _session("CAlat1", llm)
        await _turn(s, "Alert me if Nvidia drops 5 percent")
        await _turn(s, "No, never mind.")
        w.cancel()
        return s, llm, await db.pending_operation(uid, "CAlat1"), await db.list_alerts(uid)

    s, llm, pending, alerts = asyncio.run(go())
    assert len(llm.heard) == 1 and pending is None and alerts == []
    assert s.history[-1].text.startswith("Okay, I won't make that change")


# ---------- 2. follow-ups without a pronoun still pre-fetch ----------

def test_topic_follow_ups_use_the_stock_talked_about_last():
    assert plan("Any news?", ["NVDA"]) == [("get_quote", {"symbol": "NVDA"}), ("get_news", {"symbol": "NVDA"})]
    assert ("get_market_context", {"symbol": "NVDA"}) in plan("What about the market?", ["NVDA"])
    assert plan("And the price?", ["NVDA"]) == [("get_quote", {"symbol": "NVDA"})]
    assert plan("Any news on Apple?", ["NVDA"])[0] == ("get_quote", {"symbol": "AAPL"})     # a named stock wins
    for chat in ("tell me a joke", "thanks", "how are you doing", "yes"):
        assert plan(chat, ["NVDA"]) == [], chat
    assert plan("Any news?") == []                                                          # nothing to follow up on


# ---------- 3. a bare yes to an offer fetches what was offered ----------

def test_yes_to_an_offer_prefetches_read_only_data(client):
    async def go():
        llm = Proposer()
        s, uid, w = await _session("CAlat2", llm, recent=["NVDA"])
        await _turn(s, "Make me an offer")
        await _turn(s, "Yes")
        w.cancel()
        return llm

    system = asyncio.run(go()).systems[1]
    assert "get_market_context" in system and "get_news" in system and '"symbol": "NVDA"' in system
    assert "Use it only if" in system                 # marked as a guess, so the model can ignore it
    assert "propose" not in system.split("Possibly useful data")[1]


def test_yes_after_a_statement_fetches_nothing(client):
    async def go():
        llm = Proposer()
        s, uid, w = await _session("CAlat3", llm, recent=["NVDA"])
        await _turn(s, "hello")                      # the reply "Okay." offers nothing
        await _turn(s, "Yes")
        w.cancel()
        return llm

    assert "Possibly useful data" not in asyncio.run(go()).systems[1]


# ---------- 4. the model connection is warmed while the greeting plays ----------

class WarmLLM(Proposer):
    def __init__(self, fail=False):
        super().__init__()
        self.warmed, self.fail = [], fail

    async def warm(self, system):
        self.warmed.append(system)
        if self.fail:
            raise RuntimeError("model down")


def _call(client, sid):
    asyncio.run(db.register_call(sid, "inbound", "inbound"))
    with client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})}) as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": sid, "accountSid": ACCOUNT}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "hello", "last": True}))
        text = ""
        while True:
            msg = ws.receive_json()
            text += msg["token"]
            if msg["last"]:
                return text


def test_warm_up_runs_once_per_call_with_the_real_system_prompt(client, app):
    app.state.llm = WarmLLM()
    assert _call(client, "CAwarm1").strip() == "Okay."
    assert len(app.state.llm.warmed) == 1 and "StockLens Voice" in app.state.llm.warmed[0]


def test_a_failing_warm_up_never_breaks_the_call(client, app):
    app.state.llm = WarmLLM(fail=True)
    assert _call(client, "CAwarm2").strip() == "Okay."


def test_models_without_warm_up_still_work(client, app):
    assert _call(client, "CAwarm3").strip() == "Hello there! See now."


def test_gemini_warm_up_is_one_tiny_request_and_swallows_errors():
    from app.agent.llm import GeminiLLM
    seen = []

    async def generate(model, contents, config):
        seen.append((model, config.max_output_tokens, config.system_instruction, config.tools))
        raise RuntimeError("boom")

    llm = GeminiLLM.__new__(GeminiLLM)
    llm._client = N(aio=N(models=N(generate_content=generate)))
    llm._model, llm._disable_thinking, llm._tools = "m", False, ["tool"]
    asyncio.run(llm.warm("sys"))                      # must not raise
    assert seen == [("m", 1, "sys", ["tool"])]


# ---------- 5. the live test reports per-turn timing ----------

def test_latency_summary():
    import live_call
    assert live_call.latency_summary([]) is None
    s = live_call.latency_summary([2.0, 0.1, 4.0, 1.0])
    assert s == {"turns": 4, "p50_s": 1.5, "max_s": 4.0, "under_1s": 1}
