"""J1: when the model is slow, the server says "One moment" instead of leaving dead air (two of 30
answers took over 7 seconds on 2026-12-23). Written before the code."""
import asyncio
import uuid

import pytest

from app import db
from app.agent.llm import FILLER
from app.voice.session import CallSession


class Sock:
    def __init__(self):
        self.sent = []

    async def send_json(self, m):
        self.sent.append(m)

    def said(self):
        return "".join(m.get("token", "") for m in self.sent if m.get("type") == "text")


class Slow:
    def __init__(self, delay, chunks, fail=False):
        self.delay, self.chunks, self.fail = delay, chunks, fail

    async def stream(self, system, history, run_tool=None):
        await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("down")
        for c in self.chunks:
            yield c


def run(llm, script=None, nudges=(0.1, 0.4)):
    async def go():
        sid = "CA" + uuid.uuid4().hex
        sock = Sock()
        s = CallSession(sock, sid, "inbound", llm, user_id=await db.guest_user(sid))
        s.nudge_s, s.silence_s = nudges, 0
        w = asyncio.create_task(s.writer())
        await s.on_prompt("Tell me something")
        if script:
            await script(s, sock)
        else:
            await s.task
        await s.close()
        await w
        return s, sock
    return asyncio.run(go())


@pytest.fixture(autouse=True)
def _db(client):
    pass


def test_a_fast_answer_has_no_filler():
    assert run(Slow(0, ["Nvidia is up."]))[1].said() == "Nvidia is up."


def test_a_slow_answer_starts_with_one_moment_and_the_number_stays_honest():
    s, sock = run(Slow(0.25, ["Nvidia is up."]))
    assert sock.said() == "One moment. Nvidia is up."
    assert s.first_token_ms[0] >= 240                           # the filler is not counted as an answer
    assert [e["kind"] for e in s.events].count("slow") == 1
    assert s.last_reply == "Nvidia is up."                      # "say that again" repeats the answer only


def test_a_very_slow_answer_gets_a_second_sign_of_life_only():
    assert run(Slow(0.7, ["Nvidia is up."]))[1].said() == "One moment. Still checking. Nvidia is up."


def test_the_tool_filler_is_not_said_on_top():
    assert run(Slow(0.2, [FILLER, "Nvidia is up."]))[1].said() == "One moment. Nvidia is up."


def test_a_failure_after_the_filler_still_apologizes():
    assert "Sorry, I'm having trouble" in run(Slow(0.2, [], fail=True))[1].said()


def test_nothing_is_said_after_the_caller_interrupts():
    async def script(s, sock):
        await asyncio.sleep(0.15)
        await s.on_interrupt("One")
        await asyncio.sleep(0.5)
        assert sock.said() == "One moment. "
    run(Slow(2, ["late"]), script)


def test_one_sec_and_then_nothing_is_not_left_as_silence():
    s, sock = run(Slow(0, [FILLER]))
    assert sock.said().startswith("One sec.") and "Sorry, I'm having trouble" in sock.said()


def test_a_failure_right_after_one_sec_apologizes_too():
    class Dies(Slow):
        async def stream(self, system, history, run_tool=None):
            yield FILLER
            raise RuntimeError("down")
    assert "Sorry, I'm having trouble" in run(Dies(0, []))[1].said()
