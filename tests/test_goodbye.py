"""G6: a clear farewell ends the call politely, handled by the server (no model call).
Written before the code."""
import asyncio

import pytest

from app import db
from app.agent import confirm
from app.dashboard import PAGE
from app.voice.session import CallSession
from tests.conftest import FakeLLM


@pytest.mark.parametrize("text", ["Goodbye", "bye!", "Bye bye", "That's all, thanks", "No thanks, goodbye",
                                  "I'm done", "hang up", "okay bye", "Nothing else, thank you"])
def test_clear_farewells_are_recognized(text):
    assert confirm.classify_goodbye(text) is True


@pytest.mark.parametrize("text", ["goodbye to my savings, Nvidia dropped", "is that all?", "bye the way how is Apple",
                                  "tell me about the song goodbye", "press 2", "", "yes"])
def test_other_words_are_not_a_farewell(text):
    assert confirm.classify_goodbye(text) is False


class Sock:
    def __init__(self):
        self.sent = []

    async def send_json(self, m):
        self.sent.append(m)


def test_goodbye_ends_the_call_without_using_a_turn(client):
    async def go():
        uid = await db.guest_user("CAbye1")
        sock = Sock()
        s = CallSession(sock, "CAbye1", "inbound", FakeLLM(["Okay."]), user_id=uid)
        writer = asyncio.create_task(s.writer())
        await s.on_prompt("No thanks, goodbye")
        await asyncio.sleep(0.05)
        await s.close()
        await writer
        return s, sock
    s, sock = asyncio.run(go())
    assert s.ending and s.end_reason == "caller_goodbye" and s.turns == 0
    texts = [m.get("token", "") for m in sock.sent if m.get("type") == "text"]
    assert any("Goodbye" in t for t in texts)
    assert any(m.get("type") == "end" for m in sock.sent)


def test_a_question_still_gets_an_answer(client):
    async def go():
        uid = await db.guest_user("CAbye2")
        sock = Sock()
        s = CallSession(sock, "CAbye2", "inbound", FakeLLM(["Sure."]), user_id=uid)
        writer = asyncio.create_task(s.writer())
        await s.on_prompt("bye the way how is Apple")
        await s.task
        await s.close()
        await writer
        return s
    s = asyncio.run(go())
    assert not s.ending and s.turns == 1


def test_dashboard_labels_the_new_end_reason():
    assert "caller_goodbye" in PAGE and "Said goodbye" in PAGE
