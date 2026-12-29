import asyncio
import json

import pytest
from starlette.websockets import WebSocketDisconnect

from app import db
from app.agent.speech import SpeechFilter
from app.voice.session import CallSession
from tests.conftest import ACCOUNT, FakeLLM, sign

WS_URL = "wss://example.test/ws"


def _ws_headers():
    return {"x-twilio-signature": sign(WS_URL, {})}


def _setup(call_sid):
    return json.dumps({"type": "setup", "callSid": call_sid, "accountSid": ACCOUNT,
                       "from": "+12025550111", "to": "+12025550100",
                       "customParameters": {"mode": "inbound"}})


def _collect_reply(ws):
    text = ""
    while True:
        msg = ws.receive_json()
        assert msg["type"] == "text"
        text += msg["token"]
        if msg["last"]:
            return text


def test_ws_rejects_without_signature(client):
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect("/ws") as ws:
            ws.receive_text()
    assert e.value.code == 1008


def test_ws_rejects_unknown_call(client):
    with client.websocket_connect("/ws", headers=_ws_headers()) as ws:
        ws.send_text(_setup("CAunknown"))
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
    assert e.value.code == 1008


def test_ws_conversation_streams_clean_speech(client, app):
    asyncio.run(db.register_call("CAws1", "inbound", "inbound"))
    with client.websocket_connect("/ws", headers=_ws_headers()) as ws:
        ws.send_text(_setup("CAws1"))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "Hi", "last": True}))
        reply = _collect_reply(ws)
    assert reply.strip() == "Hello there! See now."
    assert app.state.llm.calls[0] == [("user", "Hi")]


# ------------- session-level tests (no network, fake socket) -------------

class FakeSocket:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


async def _run_session(llm, script, max_seconds=300, max_turns=20):
    sock = FakeSocket()
    s = CallSession(sock, "CAunit", "inbound", llm)
    s.max_seconds, s.max_turns = max_seconds, max_turns
    writer = asyncio.create_task(s.writer())
    timer = asyncio.create_task(s.call_timer())
    await script(s)
    timer.cancel()
    await s.close()
    await asyncio.wait_for(writer, 1)
    return s, sock.sent


def test_interrupt_drops_stale_tokens_and_keeps_heard_text():
    llm = FakeLLM(chunks=[f"word{i} " for i in range(30)], delay=0.01)

    async def script(s):
        await s.on_prompt("Tell me a long story")
        await asyncio.sleep(0.06)                 # a few tokens go out
        gen_before = s.generation
        await s.on_interrupt("word0 word1")
        sent_at_interrupt = len(s.out._queue) if hasattr(s.out, "_queue") else 0
        assert s.generation == gen_before + 1
        await asyncio.sleep(0.1)                  # old task must be gone
        llm.chunks = ["Short answer. "]
        llm.delay = 0
        await s.on_prompt("Just the short version")
        await asyncio.sleep(0.1)
        return sent_at_interrupt

    s, sent = asyncio.run(_run_session(llm, script))
    texts = [p["token"] for p in sent if p["type"] == "text"]
    joined = "".join(texts)
    # tokens after the interrupt point never include late words from the first reply
    assert "word29" not in joined
    assert joined.endswith("Short answer. ")
    roles = [(t.role, t.text) for t in s.history]
    assert roles[0] == ("user", "Tell me a long story")
    assert roles[1] == ("assistant", "word0 word1 (interrupted by caller)")
    assert roles[2] == ("user", "Just the short version")
    assert roles[3][0] == "assistant"
    assert s.interrupts == 1


def test_interrupt_after_generation_finished_replaces_text():
    llm = FakeLLM(chunks=["One two three four five. "])

    async def script(s):
        await s.on_prompt("Count")
        await asyncio.sleep(0.05)                 # generation done, audio still "playing"
        await s.on_interrupt("One two")

    s, _ = asyncio.run(_run_session(llm, script))
    assert s.history[-1].text == "One two (interrupted by caller)"


def test_empty_heard_does_not_assume_full_reply():
    llm = FakeLLM(chunks=["A full reply. "])

    async def script(s):
        await s.on_prompt("Hi")
        await asyncio.sleep(0.05)
        await s.on_interrupt("")

    s, _ = asyncio.run(_run_session(llm, script))
    assert "A full reply" not in s.history[-1].text


def test_model_error_says_fallback():
    class Broken:
        async def stream(self, system, history, run_tool=None):
            raise RuntimeError("boom")
            yield  # pragma: no cover

    async def script(s):
        await s.on_prompt("Hi")
        await asyncio.sleep(0.05)

    _, sent = asyncio.run(_run_session(Broken(), script))
    assert any("trouble" in p.get("token", "") for p in sent)
    assert sent[-1]["last"] is True


def test_time_limit_sends_goodbye_and_end():
    async def script(s):
        await asyncio.sleep(0.15)

    _, sent = asyncio.run(_run_session(FakeLLM(), script, max_seconds=0.05))
    assert sent[-1]["type"] == "end"
    assert "time_limit" in sent[-1]["handoffData"]
    assert "Goodbye" in sent[-2]["token"]


def test_turn_limit():
    async def script(s):
        for i in range(3):
            await s.on_prompt(f"q{i}")
            await asyncio.sleep(0.03)

    s, sent = asyncio.run(_run_session(FakeLLM(chunks=["ok. "]), script, max_turns=2))
    assert s.end_reason == "turn_limit"
    assert sent[-1]["type"] == "end"


def test_speech_filter_handles_split_urls_and_markdown():
    f = SpeechFilter()
    out = ""
    for chunk in ["Price is **2", "10** dollars, see ht", "tps://exa", "mple.com/x for more"]:
        out += f.feed(chunk)
    out += f.flush()
    assert "http" not in out and "*" not in out
    assert out.replace("  ", " ").strip() == "Price is 210 dollars, see for more"


def test_fallback_not_counted_as_latency():
    class Broken:
        async def stream(self, system, history, run_tool=None):
            raise RuntimeError("boom")
            yield  # pragma: no cover

    async def script(s):
        await s.on_prompt("Hi")
        await asyncio.sleep(0.05)

    s, _ = asyncio.run(_run_session(Broken(), script))
    assert s.first_token_ms == []


def test_yes_confirms_pending_alert_without_model(client, app):
    """A clear 'yes' after a proposal is applied by the server, not the model."""
    import asyncio
    from app import db
    from app.voice.session import CallSession

    class OneProposal:
        def __init__(self):
            self.n = 0

        async def stream(self, system, history, run_tool=None):
            self.n += 1
            if self.n == 1:
                await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
                yield "I can save an alert for when Nvidia falls 5 percent. Should I save that?"
            else:
                yield "model should not be asked"

    class WS:
        def __init__(self):
            self.out = []

        async def send_text(self, t):
            self.out.append(t)

    async def go():
        uid = await db.guest_user("CAyes1")
        s = CallSession(WS(), "CAyes1", "inbound", OneProposal(), user_id=uid)
        w = asyncio.create_task(s.writer())
        await s.on_prompt("Alert me if Nvidia drops 5 percent")
        await s.task
        await s.on_prompt("Yes")
        await s.task
        await asyncio.sleep(0.05)
        w.cancel()
        return s, await db.list_alerts(uid)

    s, alerts = asyncio.run(go())
    assert [a["symbol"] for a in alerts] == ["NVDA"]
    # Spoken form: ticker -> name, "%" -> "percent"; guests are told alerts don't call them.
    assert s.history[-1].text.startswith("Done, saved for when Nvidia falls 5 percent")
    assert "only the owner's phone" in s.history[-1].text


def test_model_is_told_about_pending_change(client, app):
    """If the answer isn't a plain yes/no, the model still learns a change is waiting."""
    import asyncio
    from app import db
    from app.voice.session import CallSession

    seen = []

    class LLM:
        async def stream(self, system, history, run_tool=None):
            seen.append(system)
            if len(seen) == 1:
                await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
            yield "I can save an alert for when Nvidia falls 5 percent. Should I save that?"

    class WS:
        async def send_text(self, t):
            pass

    async def go():
        uid = await db.guest_user("CApend1")
        s = CallSession(WS(), "CApend1", "inbound", LLM(), user_id=uid)
        w = asyncio.create_task(s.writer())
        await s.on_prompt("Alert me if Nvidia drops 5 percent")
        await s.task
        await s.on_prompt("hmm what was that again")
        await s.task
        w.cancel()

    asyncio.run(go())
    assert "waiting" not in seen[0]
    assert "A change is waiting" in seen[1] and "NVDA" in seen[1]
