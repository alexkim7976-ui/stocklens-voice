"""Barge-in when Twilio's messages arrive out of order. Written before the fix.

Twilio's docs don't say whether the 'interrupt' for the agent's old reply arrives before or
after the 'prompt' with the caller's new words. On a real call ("How about Apple?" over an
Nvidia answer) the server logged 2 interruptions and the caller kept hearing Nvidia, which is
what happens if the late interrupt cancels the NEW reply. An interrupt that arrives before
the current reply has said anything can only be about an earlier reply."""
import asyncio

from app.voice.session import CallSession


class Sock:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class LLM:
    """Nvidia gets a long answer, anything else a short one. Each reply waits a little before
    its first words, like a real model."""

    def __init__(self):
        self.asked = []

    async def stream(self, system, history, run_tool=None):
        text = history[-1].text
        self.asked.append(text)
        await asyncio.sleep(0.05)
        if "nvidia" in text.lower():
            for i in range(40):
                yield f"nvidia{i} "
                await asyncio.sleep(0.005)
        else:
            yield "Apple is at 209 dollars."


async def _session():
    sock = Sock()
    s = CallSession(sock, "CAorder", "outbound_test", LLM())
    return s, sock, asyncio.create_task(s.writer())


def _spoken(sock, after=0):
    return "".join(p["token"] for p in sock.sent[after:] if p["type"] == "text")


def test_interrupt_after_the_new_prompt_does_not_cancel_the_new_reply():
    async def go():
        s, sock, w = await _session()
        await s.on_prompt("How is Nvidia doing?")
        await s.task
        mark = len(sock.sent)
        await s.on_prompt("How about Apple?")             # the new words arrive first...
        await s.on_interrupt("nvidia0 nvidia1 nvidia2")    # ...then the interrupt for the Nvidia answer
        if s.task:
            await s.task
        await asyncio.sleep(0.05)
        w.cancel()
        return s, sock, mark

    s, sock, mark = asyncio.run(go())
    assert _spoken(sock, mark).strip() == "Apple is at 209 dollars."
    assert s.interrupts == 1
    roles = [(t.role, t.text) for t in s.history]
    assert roles[1] == ("assistant", "nvidia0 nvidia1 nvidia2 (interrupted by caller)")   # what was heard
    assert roles[2] == ("user", "How about Apple?") and roles[3] == ("assistant", "Apple is at 209 dollars.")


def test_late_interrupt_while_the_old_reply_is_still_generating():
    async def go():
        s, sock, w = await _session()
        await s.on_prompt("How is Nvidia doing?")
        await asyncio.sleep(0.08)                          # Nvidia reply is mid-stream
        mark = len(sock.sent)
        await s.on_prompt("How about Apple?")
        await s.on_interrupt("nvidia0 nvidia1")
        if s.task:
            await s.task
        await asyncio.sleep(0.05)
        w.cancel()
        return s, sock, mark

    s, sock, mark = asyncio.run(go())
    spoken = _spoken(sock, mark)
    assert "Apple is at 209 dollars." in spoken and "nvidia39" not in spoken


def test_interrupt_first_then_prompt_still_works():
    async def go():
        s, sock, w = await _session()
        await s.on_prompt("How is Nvidia doing?")
        await s.task
        mark = len(sock.sent)
        await s.on_interrupt("nvidia0 nvidia1")
        await s.on_prompt("How about Apple?")
        await s.task
        await asyncio.sleep(0.05)
        w.cancel()
        return s, sock, mark

    s, sock, mark = asyncio.run(go())
    assert _spoken(sock, mark).strip() == "Apple is at 209 dollars."


def test_interrupt_during_the_new_reply_still_cuts_it_off():
    async def go():
        s, sock, w = await _session()
        await s.on_prompt("How is Nvidia doing?")
        await asyncio.sleep(0.1)                           # words of THIS reply are already out
        await s.on_interrupt("nvidia0 nvidia1")
        await asyncio.sleep(0.2)
        w.cancel()
        return s, sock

    s, sock = asyncio.run(go())
    assert "nvidia39" not in _spoken(sock) and s.interrupts == 1


def test_yes_that_arrives_before_the_late_interrupt_of_a_cut_off_readback_saves_nothing(client):
    from app import db

    class Proposer:
        async def stream(self, system, history, run_tool=None):
            if "alert me" in history[-1].text.lower():
                await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
                yield "I can save an alert for when Nvidia falls 5 percent. Should I save that?"
            else:
                await asyncio.sleep(0.05)
                yield "Okay."

    async def go():
        uid = await db.guest_user("CAlateyes")
        s = CallSession(Sock(), "CAlateyes", "inbound", Proposer(), user_id=uid)
        w = asyncio.create_task(s.writer())
        await s.on_prompt("Alert me if Nvidia drops 5 percent")
        await s.task
        await s.on_prompt("Yes")                           # the words arrive first...
        await s.on_interrupt("I can save an alert")        # ...the read-back had been cut off
        if s.task:
            await s.task
        await asyncio.sleep(0.05)
        w.cancel()
        return await db.list_alerts(uid)

    assert asyncio.run(go()) == []
