"""H: caller silence ("Are you still there?", then a polite end) and "say that again", both handled
by the server without the model. Written before the code."""
import asyncio
import uuid

import pytest

from app import db
from app.agent import confirm
from app.config import get_settings
from app.voice.session import CallSession, speech_seconds
from app.voice.twiml import relay_twiml
from tests.conftest import FakeLLM


class Sock:
    def __init__(self):
        self.sent = []

    async def send_json(self, m):
        self.sent.append(m)

    def said(self):
        return "".join(m.get("token", "") for m in self.sent if m.get("type") == "text")


def run_session(script, llm=None, limit=0.2, greeting="Hi"):
    async def go():
        sid = "CA" + uuid.uuid4().hex
        uid = await db.guest_user(sid)
        sock = Sock()
        s = CallSession(sock, sid, "inbound", llm or FakeLLM(["Nvidia is up. ", "Anything else?"]), user_id=uid,
                        greeting=greeting)
        s.silence_s = limit
        w = asyncio.create_task(s.writer())
        q = asyncio.create_task(s.silence_watch())
        await script(s, sock)
        q.cancel()
        await s.close()
        await w
        return s, sock
    return asyncio.run(go())


@pytest.fixture(autouse=True)
def instant_speech(monkeypatch, client):
    monkeypatch.setattr("app.voice.session.speech_seconds", lambda text: 0.0)


# ---------- silence ----------

def test_speech_time_grows_with_the_words():
    assert 0 < speech_seconds("Hello there") < speech_seconds("Hello there " * 20) < 60


def test_silence_asks_once_then_ends_the_call():
    async def script(s, sock):
        await asyncio.sleep(0.35)
        assert "Are you still there?" in sock.said() and not s.ending
        await asyncio.sleep(0.4)
    s, sock = run_session(script)
    assert s.ending and s.end_reason == "silence" and sock.said().count("Are you still there?") == 1
    assert any(m.get("type") == "end" for m in sock.sent)


def test_talking_resets_the_silence_timer():
    async def script(s, sock):
        await asyncio.sleep(0.35)
        await s.on_prompt("How is Nvidia?")
        await s.task
        await asyncio.sleep(0.1)
        assert not s.ending
        await asyncio.sleep(0.2)
        assert sock.said().count("Are you still there?") == 2 and not s.ending
    run_session(script)


def test_no_nagging_while_the_agent_is_talking_or_the_caller_is_mid_sentence():
    async def script(s, sock):
        s.on_info("agentSpeaking", "on")
        await asyncio.sleep(0.4)
        assert sock.said() == ""
        s.on_info("agentSpeaking", "off")
        for _ in range(4):
            await asyncio.sleep(0.1)
            await s.on_partial("well I was thinking")
        assert sock.said() == ""
    run_session(script)


def test_yes_to_are_you_still_there_never_saves_an_open_proposal():
    class Proposer:
        async def stream(self, system, history, run_tool=None):
            if "alert me" in history[-1].text.lower():
                await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
                yield "Should I save that?"
            else:
                yield "Okay."

    async def script(s, sock):
        await s.on_prompt("Alert me if Nvidia drops 5 percent")
        await s.task
        await asyncio.sleep(0.35)
        assert "Are you still there? I haven't saved that change." in sock.said()
        await s.on_prompt("Yes")
        await s.task
        assert await db.list_alerts(s.user_id) == []
    run_session(script, llm=Proposer())


def test_zero_switches_it_off_and_twiml_asks_for_speaker_events(monkeypatch):
    async def script(s, sock):
        await asyncio.sleep(0.4)
        assert sock.said() == ""
    run_session(script, limit=0)
    assert 'events="speaker-events tokens-played"' in relay_twiml("Hi", {})
    monkeypatch.setattr(get_settings(), "silence_seconds", 0)
    assert 'events="tokens-played"' in relay_twiml("Hi", {})


# ---------- say that again ----------

@pytest.mark.parametrize("text", ["Say that again", "Can you repeat that?", "Sorry, what did you say?", "Pardon?",
                                  "Could you say that one more time please", "I didn't catch that", "Repeat please"])
def test_repeat_phrases(text):
    assert confirm.classify_repeat(text)


@pytest.mark.parametrize("text", ["Say that again but for Apple", "Repeat my alerts", "yes", "",
                                  "What did you say about Nvidia", "again"])
def test_not_a_repeat(text):
    assert not confirm.classify_repeat(text)


def test_repeat_says_the_last_reply_again_without_the_model_or_a_turn():
    llm = FakeLLM(["Nvidia is up. ", "Anything else?"])

    async def script(s, sock):
        await s.on_prompt("How is Nvidia?")
        await s.task
        await asyncio.sleep(0)
        sock.sent.clear()
        await s.on_prompt("Can you repeat that?")
        await asyncio.sleep(0.02)
        assert sock.said() == "Nvidia is up. Anything else?" and s.turns == 1 and len(llm.calls) == 1
        assert sock.sent[-1]["last"] is True
    run_session(script, llm=llm, limit=0)


def test_repeat_before_any_question_repeats_the_greeting():
    async def script(s, sock):
        await s.on_prompt("Pardon?")
        await asyncio.sleep(0.02)
        assert sock.said() == "Hi, which stock?"
    run_session(script, limit=0, greeting="Hi, which stock?")


def test_a_proposal_repeated_in_full_can_still_be_answered_even_if_it_was_cut_off():
    class Proposer:
        async def stream(self, system, history, run_tool=None):
            await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
            yield "Call you when Nvidia falls 5 percent. Should I save that?"

    async def script(s, sock):
        await s.on_prompt("Alert me if Nvidia drops 5 percent")
        await s.task
        await s.on_interrupt("Call you when")                       # cut off: a yes now must save nothing
        await s.on_prompt("Say that again")                         # ...but now it is heard in full
        await s.on_prompt("Yes")
        await s.task
        assert len(await db.list_alerts(s.user_id)) == 1
    run_session(script, llm=Proposer(), limit=0)


def test_a_repeat_that_is_cut_off_again_is_not_consent():
    class Proposer:
        async def stream(self, system, history, run_tool=None):
            if "alert me" not in history[-1].text.lower():
                yield "Okay."
                return
            await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
            yield "Should I save that?"

    async def script(s, sock):
        await s.on_prompt("Alert me if Nvidia drops 5 percent")
        await s.task
        await s.on_prompt("Say that again")
        await s.on_interrupt("Should")
        await s.on_prompt("Yes")
        await s.task
        assert await db.list_alerts(s.user_id) == []
    run_session(script, llm=Proposer(), limit=0)
