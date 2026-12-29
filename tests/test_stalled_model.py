"""Gemini sometimes doesn't answer at all (seen live on 2026-12-23, acceptance cases B2 and B3): the
caller waited 15 seconds, heard an apology, and was asked "Are you still there?" right after it.
Written before the fix."""
import asyncio
import uuid
from types import SimpleNamespace as N

import pytest

from app import db
from app.agent import llm as llm_mod
from app.agent.glossary import lookup
from app.agent.llm import GeminiLLM, Turn
from app.agent.tools import run_tool
from app.voice.session import CallSession


# ---------- a second request when the first one hangs ----------

class FakeStream:
    def __init__(self, text):
        self.text = text

    def __aiter__(self):
        async def gen():
            yield N(candidates=[N(content=N(parts=[N(text=self.text, thought=False, function_call=None)]),
                                  finish_reason="STOP")])
        return gen()


def ask(monkeypatch, behaviours, fallback="", hedge=0.05):
    """behaviours[i]: (seconds before request i answers, its text or an exception)"""
    monkeypatch.setattr(llm_mod, "HEDGE_AFTER_S", hedge)
    seen, cancelled = [], []

    async def create(model, contents, config):
        i = len(seen)
        seen.append(model)
        delay, result = behaviours[i]
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            cancelled.append(i)
            raise
        if isinstance(result, Exception):
            raise result
        return FakeStream(result)

    llm = GeminiLLM.__new__(GeminiLLM)
    llm._client = N(aio=N(models=N(generate_content_stream=create)))
    llm._model, llm._disable_thinking, llm._tools, llm._fallback = "m", False, None, fallback

    async def go():
        out = [t async for t in llm.stream("sys", [Turn("user", "hi")])]
        await asyncio.sleep(0)
        return "".join(out)
    return asyncio.run(asyncio.wait_for(go(), 3)), seen, cancelled


def test_a_hanging_request_gets_a_second_one_and_is_dropped(monkeypatch):
    out, seen, cancelled = ask(monkeypatch, [(60, "late"), (0.01, "Second.")])
    assert out == "Second." and seen == ["m", "m"] and cancelled == [0]


def test_the_first_answer_wins_if_it_comes_after_all(monkeypatch):
    out, _, cancelled = ask(monkeypatch, [(0.08, "First."), (60, "late")])
    assert out == "First." and cancelled == [1]


def test_a_normal_answer_sends_one_request(monkeypatch):
    out, seen, _ = ask(monkeypatch, [(0, "Hi."), (0, "never")])
    assert out == "Hi." and len(seen) == 1


def test_the_second_request_uses_the_fallback_model_when_there_is_one(monkeypatch):
    _, seen, _ = ask(monkeypatch, [(60, "late"), (0, "Hi.")], fallback="fb")
    assert seen == ["m", "fb"]


def test_a_failed_second_request_leaves_the_first_one_a_chance(monkeypatch):
    out, _, _ = ask(monkeypatch, [(0.2, "First."), (0, RuntimeError("down"))])
    assert out == "First."


def test_if_both_fail_the_error_is_raised(monkeypatch):
    with pytest.raises(RuntimeError):
        ask(monkeypatch, [(0.1, RuntimeError("one")), (0, RuntimeError("two"))])


def test_an_interrupt_stops_both_requests(monkeypatch):
    monkeypatch.setattr(llm_mod, "HEDGE_AFTER_S", 0.02)
    started, cancelled = [], []

    async def create(model, contents, config):
        started.append(model)
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.append(model)
            raise
    llm = GeminiLLM.__new__(GeminiLLM)
    llm._client = N(aio=N(models=N(generate_content_stream=create)))
    llm._model, llm._disable_thinking, llm._tools, llm._fallback = "m", False, None, ""

    async def go():
        async def read():
            async for _ in llm.stream("sys", [Turn("user", "hi")]):
                pass
        t = asyncio.create_task(read())
        await asyncio.sleep(0.1)
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
        await asyncio.sleep(0.01)
    asyncio.run(go())
    assert len(started) == 2 and len(cancelled) == 2


# ---------- the call itself ----------

class Sock:
    def __init__(self):
        self.sent = []

    async def send_json(self, m):
        self.sent.append(m)

    def said(self):
        return "".join(m.get("token", "") for m in self.sent if m.get("type") == "text")


class Model:
    def __init__(self, delay=0.0, fail=False):
        self.delay, self.fail, self.calls = delay, fail, 0

    async def stream(self, system, history, run_tool=None):
        self.calls += 1
        await asyncio.sleep(self.delay)
        if self.fail:
            raise TimeoutError
        yield "From the model."


def call(client, model, script, silence=0.0):
    async def go():
        sid = "CA" + uuid.uuid4().hex
        sock = Sock()
        s = CallSession(sock, sid, "inbound", model, user_id=await db.guest_user(sid))
        s.nudge_s, s.silence_s = (), silence
        w = asyncio.create_task(s.writer())
        await script(s, sock)
        await s.close()
        await w
        return sock.said()
    return asyncio.run(go())


def test_waiting_for_a_failed_answer_is_not_the_callers_silence(client):
    async def script(s, sock):
        s.quiet_since = 0
        s._heard_caller()
        watch = asyncio.create_task(s.silence_watch())
        await s.on_prompt("Tell me something")
        await s.task
        await asyncio.sleep(0.3)                    # right after the apology
        watch.cancel()
    said = call(client, Model(0.6, fail=True), script, silence=0.5)
    assert "Sorry, I'm having trouble" in said and "still there" not in said


def test_the_log_names_the_kind_of_failure(client, caplog):
    async def script(s, sock):
        await s.on_prompt("Tell me something")
        await s.task
    call(client, Model(fail=True), script)
    assert "TimeoutError" in caplog.text


def test_a_plain_glossary_question_does_not_need_the_model(client):
    model = Model(fail=True)

    async def script(s, sock):
        await s.on_prompt("What is an ETF?")
        await s.task
        await s.on_prompt("Say that again")
        await asyncio.sleep(0.05)                   # let the writer send it before the call closes
        assert s.last_reply == lookup("etf")
        assert [t.role for t in s.history[-2:]] == ["user", "assistant"]
    said = call(client, model, script)
    assert said == lookup("etf") * 2 and model.calls == 0


def test_other_questions_still_go_to_the_model(client):
    model = Model()

    async def script(s, sock):
        await s.on_prompt("What is an ETF and which one is up today?")
        await s.task
    assert call(client, model, script) == "From the model." and model.calls == 1


def test_a_waiting_change_keeps_the_model_so_it_can_ask_again(client):
    model = Model()

    async def script(s, sock):
        await s.on_prompt("Hello")
        await s.task
        r = await run_tool(s._turn_ctx(s.turns, "x"), "propose_alert",
                           {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
        assert "error" not in r, r
        s.told = (s.turns, r["summary"] + ". Should I save that?")          # and it was read out
        await s.on_prompt("What is an ETF?")
        await s.task
    call(client, model, script)
    assert model.calls == 2
