"""L4: "Explain it simply" switches this call to everyday words. Written first."""
import asyncio

import pytest

from app import db
from app.agent.confirm import classify_plain_words
from app.voice.session import CallSession


@pytest.mark.parametrize("said,want", [
    ("Simple mode", "on"), ("Can you explain that simply?", "on"), ("Use simple words please", "on"),
    ("I'm a beginner", "on"), ("In plain English please", "on"), ("explain it like I'm new to this", "on"),
    ("I don't understand, make it simpler", "on"), ("Speak normally again", "off"), ("normal mode", "off"),
    ("Turn off simple mode", "off"), ("How is Nvidia?", None), ("Is it simply down?", None), ("", None),
    ("Explain why it moved", None), ("Is the market normal today?", None),
])
def test_what_counts(said, want):
    assert classify_plain_words(said) == want


class Model:
    def __init__(self):
        self.systems = []

    async def stream(self, system, history, run_tool=None):
        self.systems.append(system)
        yield "Okay."


def talk(client, *lines):
    model = Model()
    said = []

    class WS:
        async def send_json(self, m):
            said.append(m.get("token", ""))

    async def go():
        sid = "CAplain" + str(id(model))
        await db.register_call(sid, "inbound", "inbound")
        s = CallSession(WS(), sid, "inbound", model, user_id=await db.guest_user(sid))
        w = asyncio.create_task(s.writer())
        for x in lines:
            await s.on_prompt(x)
            if s.task:
                await s.task
            await asyncio.sleep(0.01)
        await s.close()
        await w
    asyncio.run(go())
    return model.systems, "".join(said)


def test_it_lasts_for_the_call_and_can_be_switched_off(client):
    systems, said = talk(client, "How is Nvidia?", "Simple mode", "Why did it move?", "Normal mode", "How is Apple?")
    assert len(systems) == 3                                          # the switch itself needs no model
    on = ["everyday words" in s for s in systems]
    assert on == [False, True, False]
    assert "simple words from now on" in said


def test_asking_about_the_last_answer_explains_that_answer(client):
    systems, _ = talk(client, "How is Nvidia?", "Can you explain that simply?")
    assert len(systems) == 2 and "everyday words" in systems[1]


def test_it_changes_the_words_and_none_of_the_rules(client):
    systems, _ = talk(client, "Simple mode", "How is Nvidia?")
    assert "Never give investment advice" in systems[0].split("everyday words")[1] or "same rules" in systems[0]
    assert "Do not work out new numbers" in systems[0]
