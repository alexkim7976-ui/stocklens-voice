"""Review round 3: writes from interrupted replies, and cleanup when an alert call fails."""
import asyncio
import time
import uuid

from twilio.base.exceptions import TwilioRestException

from app import db
from app.worker.alert_watcher import check_once
from tests.conftest import post_signed
from tests.test_alerts_week3 import ACCOUNT, ADMIN, OWNER, calls, check, job_of, status_of


class _WS:
    async def send_text(self, t):
        pass


async def _session(llm):
    from app.voice.session import CallSession
    sid = "CA" + uuid.uuid4().hex
    return CallSession(_WS(), sid, "inbound", llm, user_id=await db.guest_user(sid)), sid


class ProposeThenSpeak:
    """Turn 1: proposes (with values the caller never asked for), then reads it back slowly."""

    def __init__(self):
        self.n = 0

    async def stream(self, system, history, run_tool=None):
        self.n += 1
        if self.n == 1:
            await run_tool("propose_alert", {"symbol": "NVDA", "direction": "either", "threshold_pct": 50})
            for w in ["I ", "can ", "set ", "an ", "alert ", "for ", "Nvidia ", "moving ", "50 ", "percent. ",
                      "Should ", "I ", "save ", "that?"]:
                await asyncio.sleep(0.05)
                yield w
        else:
            yield "ok"


# ---------- item 3: interrupted before the confirmation question ----------

def test_yes_after_cutting_off_the_readback_saves_nothing(client, app):
    async def go():
        s, _ = await _session(ProposeThenSpeak())
        w = asyncio.create_task(s.writer())
        await s.on_prompt("Alert me if Nvidia moves 5 percent")
        await asyncio.sleep(0.12)                       # agent has said "I can..."
        await s.on_interrupt("I can")
        await s.on_prompt("Yes")
        await s.task
        w.cancel()
        return await db.list_alerts(s.tool_ctx.user_id)
    assert asyncio.run(go()) == []


def test_yes_after_hearing_the_whole_readback_still_saves(client, app):
    async def go():
        s, _ = await _session(ProposeThenSpeak())
        w = asyncio.create_task(s.writer())
        await s.on_prompt("Alert me if Nvidia moves 5 percent")
        await s.task                                    # readback finished, no interrupt
        await s.on_prompt("Yes")
        await s.task
        w.cancel()
        return await db.list_alerts(s.tool_ctx.user_id)
    assert [a["threshold_pct"] for a in asyncio.run(go())] == [50.0]


# ---------- item 1: a cancelled reply can't write later ----------

class LateWriter:
    """Turn 1's reply ignores its cancel and calls a write tool 0.3 s later."""

    def __init__(self, tool, args):
        self.n, self.tool, self.args, self.result = 0, tool, args, None

    async def stream(self, system, history, run_tool=None):
        self.n += 1
        if self.n == 1:
            async def late():
                await asyncio.sleep(0.3)
                self.result = await run_tool(self.tool, self.args)
            await asyncio.shield(asyncio.ensure_future(late()))
        yield "ok"


def _late_write(tool, args):
    llm = LateWriter(tool, args)

    async def go():
        s, sid = await _session(llm)
        w = asyncio.create_task(s.writer())
        await s.on_prompt("Alert me if Nvidia drops 5 percent")
        await asyncio.sleep(0.05)
        await s.on_interrupt("")
        await asyncio.sleep(0.5)
        w.cancel()
        return llm.result, await db.pending_operation(s.tool_ctx.user_id, sid)
    return asyncio.run(go())


def test_cancelled_reply_cannot_propose_later(client, app):
    result, pending = _late_write("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
    assert result == {"error": "reply_cancelled"} and pending is None


def test_cancelled_reply_cannot_confirm_or_delete_later(client, app):
    for tool, args in (("confirm_pending", {}), ("propose_delete_alert", {"alert_id": 1}), ("cancel_pending", {})):
        result, _ = _late_write(tool, args)
        assert result == {"error": "reply_cancelled"}, tool


def test_cancelled_reply_may_still_read(client, app):
    result, _ = _late_write("get_quote", {"symbol": "NVDA"})
    assert result["symbol"] == "NVDA"


def test_write_already_running_when_interrupted_is_cancelled_next_turn(client, app):
    """asyncio can't stop a DB write already running in a worker thread. It lands, and the
    next turn's start cancels proposals from the interrupted turn, so the 'yes' can't use it."""
    class SlowDbPropose:
        def __init__(self):
            self.n = 0

        async def stream(self, system, history, run_tool=None):
            self.n += 1
            if self.n == 1:
                task = asyncio.ensure_future(run_tool("propose_alert", {"symbol": "NVDA", "direction": "down",
                                                                        "threshold_pct": 5}))
                await asyncio.shield(task)              # write in flight across the interrupt
            yield "ok"

    async def go():
        s, sid = await _session(SlowDbPropose())
        w = asyncio.create_task(s.writer())
        await s.on_prompt("Alert me if Nvidia drops 5 percent")
        await asyncio.sleep(0.01)                       # turn 1's reply has started its DB write
        await s.on_interrupt("")                        # interrupt while the write is in flight
        await asyncio.sleep(0.2)                        # the write lands
        await s.on_prompt("Yes")
        await s.task
        w.cancel()
        return await db.list_alerts(s.tool_ctx.user_id)
    assert asyncio.run(go()) == []


# ---------- item 2: cleanup after claim_alerts_with_job ----------

def _arm(client):
    client.post("/admin/market", json={"symbol": "NVDA", "change_pct": -6.2}, headers=ADMIN)


def test_twilio_rejection_cleans_up_and_retries_later(client, app, owner_alert):
    _arm(client)
    fc = app.state.twilio.calls

    def reject(**k):
        fc.created.append(k)
        raise TwilioRestException(400, "uri", "invalid number", code=21211)
    fc.create = reject
    check(client)
    st = status_of(owner_alert)
    assert st["status"] == "armed" and st["attempts"] == 1 and st["next_attempt_at"]
    assert asyncio.run(db.get_job(job_of(fc.created[0])))["state"] == "failed"


def test_daily_limit_cleans_up_and_does_not_dial(client, app, owner_alert):
    _arm(client)

    async def burn():
        for _ in range(25):
            await db.rate_allow("outbound:global", 20, 86400)
    asyncio.run(burn())
    check(client)
    assert calls(app) == []
    st = status_of(owner_alert)
    assert st["status"] == "armed" and st["attempts"] == 1


def test_lost_twilio_response_keeps_the_call_answerable_and_no_second_call(client, app, owner_alert):
    _arm(client)
    fc = app.state.twilio.calls
    real = fc.create

    def created_but_lost(**k):
        real(**k)                                       # Twilio created the call...
        raise TimeoutError("read timed out")            # ...but we never heard back
    fc.create = created_but_lost
    check(client)
    fc.create = real
    job = job_of(fc.created[0])
    assert status_of(owner_alert)["status"] == "calling"
    assert asyncio.run(db.get_job(job))["state"] == "queued"

    sid = "CA" + uuid.uuid4().hex
    twiml = post_signed(client, "/voice/outbound-answer", {"CallSid": sid, "AccountSid": ACCOUNT, "AnsweredBy": "human"},
                        query=f"job={job}").text
    assert "ConversationRelay" in twiml                 # the owner hears the alert, not a hang-up
    post_signed(client, "/voice/status", {"CallSid": sid, "CallStatus": "completed"}, query=f"job={job}")
    assert status_of(owner_alert)["status"] == "triggered"
    asyncio.run(check_once(app.state.twilio, force=True, now=time.time() + 11 * 60))
    assert len(fc.created) == 1                         # no second call


def test_lost_callback_after_an_answered_call_does_not_call_again(client, app, owner_alert):
    _arm(client)
    check(client)
    job = job_of(calls(app)[0])
    post_signed(client, "/voice/outbound-answer", {"CallSid": "CA" + uuid.uuid4().hex, "AccountSid": ACCOUNT, "AnsweredBy": "human"},
                query=f"job={job}")
    # The final status callback never arrives. 16 minutes later, recovery runs.
    asyncio.run(check_once(app.state.twilio, force=True, now=time.time() + 16 * 60))
    st = status_of(owner_alert)
    assert len(calls(app)) == 1 and st["status"] == "triggered" and st["last_result"] == "answered"


def test_server_dies_after_claim_before_dialing_recovers_with_one_call(client, app, owner_alert):
    fired = [{"id": owner_alert, "symbol": "NVDA", "direction": "down", "threshold_pct": 5.0,
              "change_pct": -6.2, "price": 123.6}]
    asyncio.run(db.claim_alerts_with_job(fired, "tok" + uuid.uuid4().hex, OWNER))   # then "crash"
    _arm(client)
    asyncio.run(check_once(app.state.twilio, force=True, now=time.time() + 60))
    assert calls(app) == [] and status_of(owner_alert)["status"] == "calling"
    asyncio.run(check_once(app.state.twilio, force=True, now=time.time() + 16 * 60))
    assert len(calls(app)) == 1                          # recovered, called exactly once
