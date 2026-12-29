"""Regression tests for the four review items: consent, callback ordering, greeting length,
and the alert greeting <-> conversation context."""
import asyncio
import uuid

import pytest

from app import db
from app.agent.confirm import has_consent
from app.agent.tools import ToolContext, run_tool
from tests.conftest import post_signed
from tests.test_alerts_week3 import ADMIN, ACCOUNT, OWNER, calls, check, job_of, status_of


# ---------- 1. a model-initiated confirm needs the caller's clear yes ----------

@pytest.mark.parametrize("said, ok", [
    ("yes", True), ("Yeah, sounds right to me", True), ("sure, go ahead", True), ("okay", True),
    ("What's Apple's price?", False), ("hmm what is apple doing", False), ("no", False),
    ("not sure", False), ("wait", False), ("yes but make it 8 percent", False), ("", False), (None, False),
])
def test_consent_rule(said, ok):
    assert has_consent(said) is ok


def _propose_then_confirm(said):
    async def go():
        sid = "CA" + uuid.uuid4().hex
        uid = await db.guest_user(sid)
        t = {"n": 1}
        ctx = ToolContext(user_id=uid, call_sid=sid, current_turn=lambda: t["n"], current_text=lambda: said)
        await run_tool(ctx, "propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
        t["n"] = 2                                   # the caller has spoken again
        r = await run_tool(ctx, "confirm_pending", {})
        return r, await db.list_alerts(uid)
    return asyncio.run(go())


def test_model_cannot_confirm_when_the_caller_asked_something_else(client, app):
    r, alerts = _propose_then_confirm("What's Apple's price?")
    assert r["status"] == "needs_caller_confirmation" and alerts == []


def test_model_can_confirm_a_wordier_yes(client, app):
    r, alerts = _propose_then_confirm("yeah that sounds good")
    assert r["status"] == "committed" and [a["symbol"] for a in alerts] == ["NVDA"]


def test_unknown_caller_words_never_count_as_consent(client, app):
    async def go():
        sid = "CA" + uuid.uuid4().hex
        uid = await db.guest_user(sid)
        t = {"n": 1}
        ctx = ToolContext(user_id=uid, call_sid=sid, current_turn=lambda: t["n"])   # no current_text
        await run_tool(ctx, "propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
        t["n"] = 2
        return await run_tool(ctx, "confirm_pending", {})
    assert asyncio.run(go())["status"] == "needs_caller_confirmation"


def test_live_session_a_misbehaving_model_saves_nothing(client, app):
    """End to end through CallSession: the model calls confirm_pending on every turn."""
    from app.voice.session import CallSession

    class EagerLLM:
        def __init__(self):
            self.n = 0

        async def stream(self, system, history, run_tool=None):
            self.n += 1
            if self.n == 1:
                await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
            else:
                await run_tool("confirm_pending", {})
            yield "ok"

    class WS:
        async def send_text(self, t):
            pass

    async def go():
        sid = "CA" + uuid.uuid4().hex
        uid = await db.guest_user(sid)
        s = CallSession(WS(), sid, "inbound", EagerLLM(), user_id=uid)
        w = asyncio.create_task(s.writer())
        for said in ("Alert me if Nvidia drops 5 percent", "Hmm, how is Apple doing today"):
            await s.on_prompt(said)
            await s.task
        w.cancel()
        return await db.list_alerts(uid)

    assert asyncio.run(go()) == []


# ---------- 2. callback ordering does not depend on clock time ----------

def _set_times(job_token, job_created, alert_id, alert_updated):
    async def go():
        def q(conn):
            with db.tx(conn):
                conn.execute("UPDATE outbound_jobs SET created_at=? WHERE token=?", (job_created, job_token))
                conn.execute("UPDATE alerts SET updated_at=? WHERE id=?", (alert_updated, alert_id))
        await db.run(q)
    asyncio.run(go())


def _answer(client, job):
    sid = "CA" + uuid.uuid4().hex
    post_signed(client, "/voice/outbound-answer", {"CallSid": sid, "AccountSid": ACCOUNT, "AnsweredBy": "human"}, query=f"job={job}")
    return sid


def test_stale_callback_with_the_same_timestamp_is_ignored(client, app, owner_alert):
    client.post("/admin/market", json={"symbol": "NVDA", "change_pct": -6.2}, headers=ADMIN)
    check(client)
    old_job = job_of(calls(app)[0])
    old_sid = _answer(client, old_job)
    post_signed(client, "/voice/status", {"CallSid": old_sid, "CallStatus": "completed"}, query=f"job={old_job}")
    client.post("/admin/alerts/reset", json={"alert_id": owner_alert}, headers=ADMIN)
    check(client)                                               # new call: alert is 'calling'
    _set_times(old_job, 1000.0, owner_alert, 1000.0)            # identical timestamps
    post_signed(client, "/voice/status", {"CallSid": old_sid, "CallStatus": "no-answer"}, query=f"job={old_job}")
    st = status_of(owner_alert)
    assert st["status"] == "calling" and st["attempts"] == 0


def test_current_call_still_closes_if_the_clock_stepped_back(client, app, owner_alert):
    client.post("/admin/market", json={"symbol": "NVDA", "change_pct": -6.2}, headers=ADMIN)
    check(client)
    job = job_of(calls(app)[0])
    _set_times(job, 999.5, owner_alert, 1000.0)                 # job looks OLDER than its own claim
    sid = _answer(client, job)
    post_signed(client, "/voice/status", {"CallSid": sid, "CallStatus": "completed"}, query=f"job={job}")
    assert status_of(owner_alert)["status"] == "triggered"      # not stuck in 'calling'


# ---------- 3 & 4. short greeting, and the conversation knows what was said ----------

def test_greeting_the_caller_hears_is_the_one_the_model_is_told(client, app, owner_alert):
    from app.voice.session import CallSession
    from app.worker.alert_watcher import alert_greeting, alert_note
    client.post("/admin/market", json={"symbol": "NVDA", "change_pct": -6.2}, headers=ADMIN)
    check(client)
    job = job_of(calls(app)[0])
    twiml = post_signed(client, "/voice/outbound-answer", {"CallSid": "CA" + uuid.uuid4().hex,
                                                           "AccountSid": ACCOUNT, "AnsweredBy": "human"}, query=f"job={job}").text
    ctx = asyncio.run(db.get_job(job))["context"]
    heard = alert_greeting(ctx)
    assert f'welcomeGreeting="{heard}"' in twiml
    assert len(heard.split()) <= 40          # only when Twilio decided "person?" before asking us; see test_only_this_stock
    s = CallSession(None, "CAx", "alert", app.state.llm, user_id=1, can_call=True,
                    greeting=heard, extra_note=alert_note(ctx), recent_symbols=["NVDA"])
    assert f'already heard: "{heard}"' in s.system


def test_bare_yes_to_the_greeting_offer_fetches_the_comparison(client, app):
    from app.voice.session import CallSession
    seen = []

    class LLM:
        async def stream(self, system, history, run_tool=None):
            seen.append(system)
            yield "ok"

    class WS:
        async def send_text(self, t):
            pass

    async def go():
        uid = await db.owner_user(OWNER)
        s = CallSession(WS(), "CA" + uuid.uuid4().hex, "alert", LLM(), user_id=uid, can_call=True,
                        recent_symbols=["NVDA"])
        w = asyncio.create_task(s.writer())
        await s.on_prompt("Yes")
        await s.task
        await s.on_prompt("Yes")                                 # later turns: no special case
        await s.task
        w.cancel()

    asyncio.run(go())
    assert "get_market_context" in seen[0] and '"symbol": "NVDA"' in seen[0]
    assert "Data already fetched" not in seen[1]


# ---------- review round 2: whole-utterance consent, next-turn linkage, per-turn binding ----------

class _Eager:
    """Turn 1 proposes; every later turn force-calls confirm_pending (a misbehaving model)."""

    def __init__(self):
        self.n = 0

    async def stream(self, system, history, run_tool=None):
        self.n += 1
        if self.n == 1:
            await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
        else:
            await run_tool("confirm_pending", {})
        yield "I can save an alert for when Nvidia falls 5 percent. Should I save that?" if self.n == 1 else "ok"


class _WS:
    async def send_text(self, t):
        pass


def _session_alerts(utterances, llm, settle=0.0, between=None):
    from app.voice.session import CallSession

    async def go():
        sid = "CA" + uuid.uuid4().hex
        uid = await db.guest_user(sid)
        s = CallSession(_WS(), sid, "inbound", llm, user_id=uid)
        w = asyncio.create_task(s.writer())
        for i, u in enumerate(utterances):
            await s.on_prompt(u)
            if between and i in between:
                await between[i](s)
            elif s.task:
                await asyncio.wait({s.task}, timeout=2)
        if settle:
            await asyncio.sleep(settle)
        w.cancel()
        return s, await db.list_alerts(uid)
    return asyncio.run(go())


FALSE_YES = ["Sure, tell me about Apple.", "Okay, change it to Apple.", "Yes, I have another question.",
             "Yes, if the market recovers.", "Yes, change the direction to up.", "what about apple, yes"]


@pytest.mark.parametrize("said", FALSE_YES)
def test_yes_followed_by_something_else_is_not_consent(said, client, app):
    assert has_consent(said) is False
    _, alerts = _session_alerts(["Alert me if Nvidia drops 5 percent", said], _Eager())
    assert alerts == []


@pytest.mark.parametrize("said", ["yes", "Yeah, sounds right to me", "sure, go ahead", "Yes please, thank you"])
def test_plain_yes_variants_still_work(said, client, app):
    _, alerts = _session_alerts(["Alert me if Nvidia drops 5 percent", said], _Eager())
    assert [a["symbol"] for a in alerts] == ["NVDA"]


def test_a_later_yes_answers_the_latest_question_not_an_old_proposal(client, app):
    """Turn 1 proposes, turn 2 asks about Apple, turn 3 "yes" (to "want the news?")."""
    s, alerts = _session_alerts(["Alert me if Nvidia drops 5 percent", "What about Apple?", "yes"], _Eager())
    assert alerts == []
    assert not s.history[-1].text.startswith("Done")           # the server didn't hijack the "yes"


def test_reproposing_keeps_the_question_open(client, app):
    class Repropose:
        def __init__(self):
            self.n = 0

        async def stream(self, system, history, run_tool=None):
            self.n += 1
            if self.n <= 2:                                     # asked again on turn 2
                await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
            yield "I can save an alert for when Nvidia falls 5 percent. Should I save that?"

    _, alerts = _session_alerts(["Alert me if Nvidia drops 5 percent", "Wait, what was the level?", "yes"],
                                Repropose())
    assert [a["symbol"] for a in alerts] == ["NVDA"]


def test_slow_reply_cannot_use_newer_words_or_turns(client, app):
    """Turn 1's reply is slow to cancel and proposes AFTER the caller already moved on.
    Bound to turn 1, that proposal is stale by turn 3, so the caller's "yes" there (to an
    unrelated question) can't save an alert the caller never heard."""
    class SlowPropose:
        def __init__(self):
            self.n = 0

        async def stream(self, system, history, run_tool=None):
            self.n += 1
            if self.n == 1:
                async def late():
                    await asyncio.sleep(0.3)
                    return await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down",
                                                            "threshold_pct": 5})
                await asyncio.shield(asyncio.ensure_future(late()))     # ignores the cancel
            yield "Apple is up. Want the news?"

    model = SlowPropose()

    async def interrupt_now(s):
        while model.n == 0:                                     # turn 1's reply has started (on a slow computer, later)
            await asyncio.sleep(0.01)
        await s.on_interrupt("")                                # caller cuts in; cancel is ignored

    async def late_proposal_lands(s):
        await asyncio.sleep(0.5)                                # turn 2 is under way when it lands

    _, alerts = _session_alerts(["Alert me if Nvidia drops 5 percent", "How is Apple?", "yes"],
                                model, between={0: interrupt_now, 1: late_proposal_lands})
    assert alerts == []


# ---------- review round 2: claim and job creation are one transaction ----------

def test_old_callback_right_after_a_new_claim_is_ignored(client, app, owner_alert):
    client.post("/admin/market", json={"symbol": "NVDA", "change_pct": -6.2}, headers=ADMIN)
    check(client)
    old_job = job_of(calls(app)[0])
    old_sid = _answer(client, old_job)
    post_signed(client, "/voice/status", {"CallSid": old_sid, "CallStatus": "completed"}, query=f"job={old_job}")
    client.post("/admin/alerts/reset", json={"alert_id": owner_alert}, headers=ADMIN)

    # The new claim happens, and before Twilio is even asked to dial, the old call's
    # callback is delivered again.
    fired = [{"id": owner_alert, "symbol": "NVDA", "direction": "down", "threshold_pct": 5.0,
              "change_pct": -6.2, "price": 123.6}]
    won = asyncio.run(db.claim_alerts_with_job(fired, "tok" + uuid.uuid4().hex, OWNER))
    assert [a["id"] for a in won] == [owner_alert]
    post_signed(client, "/voice/status", {"CallSid": old_sid, "CallStatus": "completed"}, query=f"job={old_job}")
    st = status_of(owner_alert)
    assert st["status"] == "calling" and st["trigger_count"] == 1     # untouched by the old call


def test_claim_creates_no_job_when_nothing_is_won(client, app, owner_alert):
    fired = [{"id": owner_alert, "symbol": "NVDA", "direction": "down", "threshold_pct": 5.0,
              "change_pct": -6.2, "price": 123.6}]
    asyncio.run(db.claim_alerts_with_job(fired, "tokA" + uuid.uuid4().hex, OWNER))
    tok = "tokB" + uuid.uuid4().hex
    assert asyncio.run(db.claim_alerts_with_job(fired, tok, OWNER)) == []   # already 'calling'
    assert asyncio.run(db.get_job(tok)) is None
