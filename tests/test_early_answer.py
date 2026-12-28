"""Q2: a faster first word. The answer is started while the caller is still talking and used only if the final
words are the same. A wrong guess costs a model request and nothing else: nothing said, saved, or remembered
from words that were never finished. Written before the code."""
import asyncio
import json
import time

import pytest

from app import db
from app.agent.llm import FILLER
from app.config import get_settings
from app.voice import session as mod
from app.voice.session import CallSession
from tests.test_partial_prompts import Sock


class Model:
    """Takes `wait` seconds to its first word, like the real one."""

    def __init__(self, wait=0.3, script=None):
        self.wait, self.asked, self.systems, self.cancelled, self.script = wait, [], [], 0, script

    async def stream(self, system, history, run_tool=None):
        self.asked.append(history[-1].text)
        self.systems.append(system)
        try:
            await asyncio.sleep(self.wait)
            if self.script:
                async for c in self.script(history[-1].text, run_tool):
                    yield c
                return
            yield history[-1].text
        except (asyncio.CancelledError, GeneratorExit):
            self.cancelled += 1
            raise


@pytest.fixture(autouse=True)
def quick(monkeypatch, client):
    monkeypatch.setattr(mod, "DRAFT_SETTLE_S", 0.03)


async def session(model, **kw):
    sid = "CAearly" + str(time.time_ns())
    uid = await db.guest_user(sid)
    s = CallSession(Sock(), sid, kw.pop("mode", "inbound"), model, user_id=uid, **kw)
    s.test_writer = asyncio.create_task(s.writer())
    return s


async def finish(s):
    if s.task:
        await s.task
    await s.close()
    await s.test_writer
    return "".join(m.get("token", "") for m in s.ws.sent)


def kinds(s):
    return [e["kind"] for e in s.events]


def test_the_wait_is_shorter_by_the_head_start():
    async def once(partial):
        m = Model(wait=0.4)
        s = await session(m)
        if partial:
            await s.on_partial("How is Nvidia doing")
        await asyncio.sleep(0.3)                       # the pause Twilio needs to know they are finished
        await s.on_prompt("How is Nvidia doing?")
        said = await finish(s)
        return s, m, said
    s, m, said = asyncio.run(once(True))
    slow, _, same = asyncio.run(once(False))
    assert s.first_token_ms[0] < 250 and slow.first_token_ms[0] >= 390
    assert len(m.asked) == 1 and "Nvidia doing" in said and "early_answer" in kinds(s) and "early_answer" not in kinds(slow)
    ev = next(e for e in s.events if e["kind"] == "early_answer")
    assert 200 <= ev["detail"]["lead_ms"] <= 600


@pytest.mark.parametrize("final", ["How is Nvidia doing compared to AMD?", "How is Apple doing?", "How is Nvidia"])
def test_other_final_words_throw_it_away(final):
    async def go():
        m = Model(wait=0.05)
        s = await session(m)
        await s.on_partial("How is Nvidia doing")
        await asyncio.sleep(0.15)
        await s.on_prompt(final)
        return s, m, await finish(s)
    s, m, said = asyncio.run(go())
    assert m.asked == ["How is Nvidia doing", final] and said.strip() == final and "early_answer" not in kinds(s)
    assert [t.text for t in s.history if t.role == "user"] == [final]


def test_nothing_is_said_or_remembered_before_the_words_are_final():
    async def go():
        m = Model(wait=0.01)
        s = await session(m)
        await s.on_partial("How is Nvidia doing")
        await asyncio.sleep(0.2)
        before = (list(s.ws.sent), len(s.history), s.turns, s.generation, kinds(s))
        await finish(s)
        return before
    sent, history, turns, gen, k = asyncio.run(go())
    assert sent == [] and history == 0 and turns == 0 and gen == 0 and k == ["connected"]


def test_a_change_is_never_proposed_early_but_works_after_the_final_words():
    async def script(q, run_tool):
        yield FILLER
        r = await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
        yield r["status"]

    async def go(final):
        s = await session(Model(wait=0.01, script=script))
        await s.on_partial("Alert me if Nvidia drops 5 percent")
        await asyncio.sleep(0.2)
        early = await db.pending_operation(s.user_id, s.call_sid)
        if final:
            await s.on_prompt("Alert me if Nvidia drops 5 percent.")
            await s.task
        op = await db.pending_operation(s.user_id, s.call_sid)
        said = await finish(s)
        return early, op, said, s
    early, op, said, s = asyncio.run(go(True))
    assert early is None and op is not None and op["proposed_turn"] == 1 and "awaiting" in said
    assert kinds(s).count("early_answer") == 1 and "proposed" in kinds(s)
    early, op, said, _ = asyncio.run(go(False))
    assert early is None and op is None and said == ""


def test_reading_tools_may_run_early_with_this_callers_data():
    async def script(q, run_tool):
        r = await run_tool("get_quote", {"symbol": "NVDA"})
        yield str(r["change_pct_today"])

    async def go():
        s = await session(Model(wait=0.01, script=script))
        await db.show_judge_market(s.user_id, "NVDA", -6.2, time.time() + 60)
        await s.on_partial("Tell me about Nvidia please")
        await asyncio.sleep(0.15)
        await s.on_prompt("Tell me about Nvidia, please.")
        return await finish(s)
    assert "6.2" in asyncio.run(go())


@pytest.mark.parametrize("said", ["Okay thanks, goodbye", "yes please save it", "Hold on a second", "Say that again please", "Show me a demo", "What is an ETF",
                                  "Speak slower please", "What did I miss", "Stop calling me now", "So how", "Nvidia"])
def test_words_the_server_answers_itself_never_reach_the_model(said):
    async def go():
        m = Model(wait=0.01)
        s = await session(m)
        await s.on_partial(said)
        await asyncio.sleep(0.12)
        await finish(s)
        return m
    assert asyncio.run(go()).asked == []


@pytest.mark.parametrize("state", ["code_entry", "judge_entry", "on_hold"])
def test_a_spoken_code_or_the_room_never_reaches_the_model(state):
    async def go():
        m = Model(wait=0.01)
        s = await session(m)
        setattr(s, state, True)
        await s.on_partial("four eight two nine one four")
        await asyncio.sleep(0.12)
        setattr(s, state, False)
        await finish(s)
        return m
    assert asyncio.run(go()).asked == []


def test_not_while_a_question_waits_for_yes_or_no():
    async def go():
        m = Model(wait=0.01)
        s = await session(m)
        await db.create_operation("op_early" + s.call_sid, s.user_id, s.call_sid, "create_alert",
                                  json.dumps({"symbol": "NVDA", "direction": "down", "threshold_pct": 5}), 0)
        await s.on_partial("well make it seven percent")
        await asyncio.sleep(0.12)
        await finish(s)
        return m
    assert asyncio.run(go()).asked == []


def test_not_while_we_are_still_answering():
    async def go():
        m = Model(wait=0.3)
        s = await session(m)
        await s.on_prompt("How is Nvidia?")
        await s.on_partial("Wait how is Apple doing")
        await asyncio.sleep(0.12)
        n = list(m.asked)
        await finish(s)
        return n
    assert asyncio.run(go()) == ["How is Nvidia?"]


def test_words_that_keep_changing_start_nothing_and_guesses_are_limited(monkeypatch):
    async def go():
        m = Model(wait=1.0)
        s = await session(m)
        for t in ("How is", "How is Nvidia", "How is Nvidia doing", "How is Nvidia doing compared"):
            await s.on_partial(t)
            await asyncio.sleep(0.005)
        flowing = len(m.asked)
        await asyncio.sleep(0.1)
        for t in ("How is Nvidia doing compared to AMD", "How is Nvidia doing compared to AMD and Intel", "How is Nvidia doing compared to AMD and Intel now"):
            await s.on_partial(t)
            await asyncio.sleep(0.1)
        total = len(m.asked)
        await finish(s)
        return flowing, total, m.cancelled
    flowing, total, cancelled = asyncio.run(go())
    assert flowing == 0 and total == mod.DRAFTS_PER_TURN == 2 and cancelled == 2


def test_an_interruption_changes_the_history_so_the_guess_is_not_used():
    """The interrupt says how much was heard. An answer prepared without knowing that is thrown away."""
    async def go():
        m = Model(wait=0.01)
        s = await session(m)
        await s.on_prompt("How is Nvidia?")
        await s.task
        await s.on_partial("And how is Apple doing")
        await asyncio.sleep(0.1)
        await s.on_interrupt("How is")
        await s.on_prompt("And how is Apple doing?")
        await finish(s)
        return m, s
    m, s = asyncio.run(go())
    assert m.asked.count("And how is Apple doing?") == 1 and "early_answer" not in kinds(s)


def test_if_the_early_answer_fails_the_normal_one_is_asked_for():
    class Flaky(Model):
        async def stream(self, system, history, run_tool=None):
            self.asked.append(history[-1].text)
            if len(self.asked) == 1:
                raise RuntimeError("503")
            yield "Fine."

    async def go():
        m = Flaky()
        s = await session(m)
        await s.on_partial("How is Nvidia doing")
        await asyncio.sleep(0.1)
        await s.on_prompt("How is Nvidia doing?")
        return m, await finish(s), s
    m, said, s = asyncio.run(go())
    assert said.strip() == "Fine." and len(m.asked) == 2


def test_the_model_gets_the_same_facts_either_way():
    async def go(partial):
        m = Model(wait=0.01)
        s = await session(m)
        if partial:
            await s.on_partial("Why did Nvidia move today")
            await asyncio.sleep(0.12)
        await s.on_prompt("Why did Nvidia move today?")
        await finish(s)
        return m.systems, s
    (a,), s = asyncio.run(go(True))
    (b,), _ = asyncio.run(go(False))
    import re
    cut = lambda t: re.sub(r"\d{2}:\d{2}:\d{2}", "", t)  # noqa: E731
    assert cut(a) == cut(b) and "get_news" in a
    assert s.recent_symbols == ["NVDA"] and "lookup" in kinds(s)


def test_it_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(get_settings(), "early_answer", False)

    async def go():
        m = Model(wait=0.01)
        s = await session(m)
        await s.on_partial("How is Nvidia doing")
        await asyncio.sleep(0.1)
        await finish(s)
        return m
    assert asyncio.run(go()).asked == []


def test_hanging_up_stops_it():
    async def go():
        m = Model(wait=5)
        s = await session(m)
        await s.on_partial("How is Nvidia doing")
        await asyncio.sleep(0.1)
        await s.close()
        await asyncio.sleep(0.05)
        await s.test_writer
        return m
    m = asyncio.run(go())
    assert len(m.asked) == 1 and m.cancelled == 1


def test_a_very_old_guess_is_not_used(monkeypatch):
    monkeypatch.setattr(mod, "PARTIAL_TTL_S", 0.05)

    async def go():
        m = Model(wait=0.01)
        s = await session(m)
        await s.on_partial("How is Nvidia doing")
        await asyncio.sleep(0.2)
        await s.on_prompt("How is Nvidia doing?")
        await finish(s)
        return m
    assert len(asyncio.run(go()).asked) == 2


def test_made_up_names_stay_made_up(monkeypatch):
    from app import fiction
    monkeypatch.setattr(get_settings(), "fictional_companies", True)
    name = fiction.NAMES["NVDA"]

    async def go():
        m = Model(wait=0.01)
        s = await session(m)
        await s.on_partial(f"How is {name} doing")
        await asyncio.sleep(0.12)
        await s.on_prompt(f"How is {name} doing?")
        return m, await finish(s)
    m, said = asyncio.run(go())
    assert len(m.asked) == 1 and "Nvidia" not in m.asked[0] and "Nvidia" not in m.systems[0] and name in said
