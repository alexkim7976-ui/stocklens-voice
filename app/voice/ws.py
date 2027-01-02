"""ConversationRelay WebSocket endpoint."""
import asyncio
import contextlib
import json
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

import time

from app import db, live, mailer
from app.config import get_settings
from app.logutil import brief, log_event, survived
from app.security import websocket_signature_ok
from app.voice.session import OPENINGS, SESSIONS, CallSession, judge_greeting, phone_blocker, resume_greeting
from app.voice.twiml import NOT_CONNECTED, RETRIED
from app.privacy import PhoneNumber
from app.worker.alert_watcher import OWNER_ON_LINE, USERS_ON_LINE, alert_greeting, alert_note
from app.worker.briefing import briefing_greeting, briefing_note

router = APIRouter()
log = logging.getLogger("ws")

SETUP_TIMEOUT_S = 5
WARM_TIMEOUT_S = 8
MAX_MESSAGE_BYTES = 64_000
MAX_PROMPT_CHARS = 2000         # over two minutes of speech; more is not a question
OWNER_MODES = ("alert", "briefing", "outbound_test")   # calls placed to OWNER_PHONE
# Twilio comes back after these, up to three quick tries. 1005 is how our own web server reports a
# connection that broke without a goodbye (found with scripts/e2e_fake_phone.py, not in any manual).
RECONNECT_CODES = {1001, 1005, 1006, 1011, 1012, 1013}
GRACE_S = 12.0                                           # a little longer than those tries can take
_BACKGROUND: set[asyncio.Task] = set()                   # keeps a reference, or a task may vanish mid-way
WATCHER_REST_S = 1.0
WRITE_AGAIN_S = (0.5, 2, 10, 50)
ACTIVE: dict[str, WebSocket] = {}  # call_sid -> live socket (one lease per call)


async def _warm(warm, system: str) -> None:
    """Best effort: a slow or failing warm-up must never affect the call."""
    try:
        await asyncio.wait_for(warm(system), WARM_TIMEOUT_S)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        log.info("warm-up failed: %s", brief(e))


@router.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    # 1) Verify Twilio's signature on the upgrade request BEFORE accepting.
    if not websocket_signature_ok(ws.headers.get("x-twilio-signature", "")):
        log.warning("ws rejected: bad signature")
        await ws.close(code=1008)
        return
    await ws.accept()

    # 2) First message must be a valid setup for a call we know about.
    try:
        setup = json.loads(await asyncio.wait_for(ws.receive_text(), SETUP_TIMEOUT_S))
    except Exception:
        await ws.close(code=1008)
        return
    setup = setup if isinstance(setup, dict) else {}
    call_sid = setup.get("callSid")
    call_sid = call_sid if isinstance(call_sid, str) else ""
    try:
        call = await db.patiently(lambda: db.get_call(call_sid)) if setup.get("type") == "setup" else None
    except Exception as e:  # noqa: BLE001 - Twilio then asks /voice/ended, which has words for it
        log.warning("call not read call=%s err=%s", call_sid[:40], brief(e))
        await ws.close(code=1011)
        return
    if (call is None or call["ended_at"] is not None
            or setup.get("accountSid") != get_settings().twilio_account_sid):
        log.warning("ws rejected: unknown call or account")
        await ws.close(code=1008)
        return

    # 3) One live socket per call. Twilio coming back after a broken connection picks up the
    # conversation; any other second setup starts a new one.
    back = setup.get("connectionType") == "reconnect" and get_settings().application_reconnect
    session = SESSIONS.get(call_sid)
    going_on = back and session is not None and not session.finished
    try:
        if going_on:
            await _attach(session, ws)
            session.event("reconnected")
            log_event(log, "call_reconnected", call=call_sid, attempt=str(setup.get("reconnectAttempt"))[:4])
        else:
            session = await _start(ws, setup, call, after_restart=back)
        NOT_CONNECTED.pop(call_sid, None)
        RETRIED.discard(call_sid)
    except BaseException as e:
        session = SESSIONS.get(call_sid)
        mine = session is not None and session.ws is ws and not session.finished
        if going_on or not isinstance(e, Exception) or isinstance(e, WebSocketDisconnect):
            if mine:                          # it broke again before anyone listened: a call must belong to someone
                _detach(session)
            raise
        # Something of ours broke. /voice/ended starts the conversation once more, or says that it can't; so the
        # call itself is not over, and nothing of this attempt may stay behind.
        log.warning("conversation not started call=%s err=%s", call_sid, survived(e))
        if ACTIVE.get(call_sid) is ws:
            ACTIVE.pop(call_sid, None)
        if mine:
            _forget(session)
            await finish(session)
        _later(_end_if_nobody_came(call_sid))
        await _hang_up_socket(ws, 1011)
        return
    await _listen(session, ws)


# ---------------- a conversation and the sockets it lives on ----------------

def _later(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)
    return task


async def _hang_up_socket(ws: WebSocket, code: int = 1000) -> None:
    with contextlib.suppress(Exception):
        await asyncio.wait_for(ws.close(code=code), 5)


async def _kept_up(session: CallSession, name: str, work) -> None:
    """A watcher of the call (silence, time limit, voicemail). If it breaks it is started again: without it a line
    could stay open, or silent, until Twilio cuts it."""
    while True:
        try:
            await work()
            return
        except Exception as e:  # noqa: BLE001
            log.warning("%s restarted call=%s err=%s", name, session.call_sid, survived(e))
        await asyncio.sleep(WATCHER_REST_S)


async def _written(name: str, work) -> None:
    """One thing to write down after a call, tried again for a minute if the database can't right now."""
    try:
        await db.patiently(work, WRITE_AGAIN_S)
    except Exception as e:  # noqa: BLE001 - the next thing may still work
        log.warning("%s not written err=%s", name, brief(e))


async def _attach(session: CallSession, ws: WebSocket) -> None:
    old, session.ws, session.detached = session.ws, ws, False      # first: the old handler must see it was replaced
    session.new_line()
    if session.grace is not None:
        session.grace.cancel()
    if session.pen is not None:
        session.pen.cancel()
        await asyncio.wait({session.pen}, timeout=1)
    session.quiet_since = max(session.quiet_since, time.monotonic())
    ACTIVE[session.call_sid] = ws
    session.pen = asyncio.create_task(session.writer())
    if old is not None and old is not ws:
        _later(_hang_up_socket(old))


def _detach(session: CallSession) -> None:
    """The socket broke, but the caller is probably still on the phone. The conversation waits for Twilio to
    come back; a reply that is being prepared goes on, and what it says is kept."""
    session.detached = True
    session.event("dropped")
    session.pen.cancel()
    session.grace = asyncio.create_task(_give_up_after(session, GRACE_S))


async def _give_up_after(session: CallSession, seconds: float) -> None:
    await asyncio.sleep(seconds)
    _later(finish(session))


async def _end_if_nobody_came(call_sid: str) -> None:
    await asyncio.sleep(GRACE_S)
    if call_sid not in SESSIONS:
        await _written("call", lambda: db.finish_call(call_sid, 0, 0, None, None, "trouble"))


async def call_is_over(call_sid: str) -> None:
    """Twilio says the phone call has ended: nobody is coming back."""
    session = SESSIONS.get(call_sid)
    if session is not None and session.detached:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(_later(finish(session))), 5)


async def _start(ws: WebSocket, setup: dict, call: dict, after_restart: bool = False) -> CallSession:
    call_sid = call["call_sid"]
    old_ws, old = ACTIVE.get(call_sid), SESSIONS.pop(call_sid, None)
    ACTIVE[call_sid] = ws
    if old_ws is not None:
        _later(_hang_up_socket(old_ws))
    if old is not None:
        old.ws = None                                    # so its handler leaves the call open for this one
        _later(finish(old))

    greeting, note, symbols, alerts = None, "", [], []
    caller = PhoneNumber(setup.get("from") if call["direction"] == "inbound" else None)
    if call.get("from_browser"):
        caller = PhoneNumber("client:web-unknown")      # decided at /voice/incoming, not by this message
    resumed = json.loads(call["resume_symbols"]) if call.get("resume_symbols") else []
    if call["mode"] in ("inbound", "owner_inbound", "judge_inbound"):
        user_id = await db.guest_user(call_sid)       # throwaway user per demo call
        if resumed:
            greeting, symbols = resume_greeting(resumed), resumed
        if call["mode"] == "judge_inbound":
            greeting = await judge_greeting(caller, ws.app.state.twilio)
    elif call["mode"] == "guest_alert":
        job = await db.get_job(call["job_token"])
        user_id = job["context"]["user_id"]
        caller = PhoneNumber(await db.verified_phone(user_id))       # None once expired or opted out
        greeting, note = alert_greeting(job["context"]), alert_note(job["context"])
        alerts = job["context"].get("alerts", [])
        symbols = [a["symbol"] for a in alerts]
    else:
        user_id = await db.owner_user(get_settings().owner_phone)
        if call["mode"] == "alert" and call.get("job_token"):
            job = await db.get_job(call["job_token"])
            if job is not None:
                greeting, note = alert_greeting(job["context"]), alert_note(job["context"])
                alerts = job["context"].get("alerts", [])
                symbols = [a["symbol"] for a in alerts]
        elif call["mode"] == "briefing" and call.get("job_token"):
            job = await db.get_job(call["job_token"])
            if job is not None:
                greeting, note = briefing_greeting(job["context"]), briefing_note(job["context"])
                # Biggest move first, the same order the greeting used.
                symbols = [q["symbol"] for q in sorted(job["context"].get("quotes", []),
                                                       key=lambda q: -abs(q["change_pct"]))]
    if after_restart:
        # Only the database is left. A question asked before must not be answered now, and nobody is
        # taken for the owner or a judge again without typing the code.
        await db.cancel_open_operations(call_sid)
        symbols = json.loads(call["live_symbols"]) if call.get("live_symbols") else symbols
    session = CallSession(ws, call_sid, call["mode"], ws.app.state.llm, user_id=user_id,
                          can_call=call["mode"] in OWNER_MODES or (call["mode"] == "guest_alert" and bool(caller)),
                          caller=caller, twilio=ws.app.state.twilio, attested=bool(call.get("attested")),
                          is_owner=call["mode"] in OWNER_MODES, resumed=bool(resumed),
                          pin_entry=call["mode"] == "owner_inbound",
                          greeting=greeting, extra_note=note, recent_symbols=symbols, alerts=alerts,
                          opening=OPENINGS.get(call["mode"]) if call.get("screening") == 1 else None)
    if call["mode"] in OWNER_MODES:
        await session.apply_prefs(user_id)
    session.call = call
    if call["direction"] == "outbound":
        session.slow = bool((await db.person_prefs(user_id))["slow"])
    if after_restart:
        session.max_seconds = max(0, session.max_seconds - (time.time() - call["created_at"]))
    if call["mode"] == "judge_inbound" and not after_restart:           # the code was typed at /voice/judge-gate
        session.judge = True
        session.judge_offer = await phone_blocker(caller, ws.app.state.twilio) is None
    warm = getattr(ws.app.state.llm, "warm", None)
    warmer = asyncio.create_task(_warm(warm, session.system)) if warm and get_settings().llm_warmup else None
    session.jobs = [t for t in (
        warmer, asyncio.create_task(_kept_up(session, "time limit", session.call_timer)),
        asyncio.create_task(_kept_up(session, "silence watch", session.silence_watch)),
        asyncio.create_task(_kept_up(session, "voicemail watch", session.screen_watch)) if session.held is not None else None) if t is not None]
    session.pen = asyncio.create_task(session.writer())
    log_event(log, "call_connected", call=call_sid, mode=call["mode"])

    if call["mode"] == "guest_alert":
        USERS_ON_LINE.add(user_id)
    if call.get("from_browser"):
        live.start_for_page(call_sid, call["mode"], session.last_reply or "")
    if call["mode"] in OWNER_MODES:
        live.start(call_sid, call["mode"], session.last_reply or "")
        OWNER_ON_LINE.add(call_sid)           # the watcher holds its calls until this one ends
    SESSIONS[call_sid] = session
    if call["mode"] in (*OPENINGS, "outbound_test"):      # the verdict may have come before this conversation
        verdict = (await db.get_call(call_sid))["answered_by"]
        if verdict:
            await session.on_verdict(verdict)
    if after_restart:
        session.event("reconnected")
        if session.held is None and not session.ending:
            await session.back_after_restart()
    return session


async def _heard(session: CallSession, msg: dict) -> None:
    """One message from Twilio."""
    call_sid, user_id = session.call_sid, session.line_user
    kind = msg.get("type")
    if kind == "prompt":
        if msg.get("last", True):
            await session.on_prompt(str(msg.get("voicePrompt") or "")[:MAX_PROMPT_CHARS])
            if session.verified_guest:      # the code can be spoken too
                USERS_ON_LINE.add(user_id)
        else:   # partialPrompts: the caller is still talking (lookups only, see on_partial)
            await session.on_partial(str(msg.get("voicePrompt", ""))[:MAX_PROMPT_CHARS])
    elif kind == "interrupt":
        await session.on_interrupt(str(msg.get("utteranceUntilInterrupt") or "")[:MAX_PROMPT_CHARS])
    elif kind == "info":
        # Twilio's 'info' messages (tokens played, config updates). Their format isn't fully
        # documented yet, so only the name and size are recorded, never the text.
        name = msg.get("name") if isinstance(msg.get("name"), str) else "unknown"
        name = name if name[:40] in session.info_counts or len(session.info_counts) < 20 else "other"
        session.info_counts[name[:40]] = session.info_counts.get(name[:40], 0) + 1
        if session.info_counts[name[:40]] <= 3:
            log_event(log, "relay_info", call=call_sid, name=name[:40],
                      value_type=type(msg.get("value")).__name__, size=len(json.dumps(msg.get("value"))))
        session.on_info(name, msg.get("value"))
    elif kind == "dtmf":
        await session.on_dtmf(str(msg.get("digit", "")))
        if session.verified_owner:    # only after the PIN: a spoofed caller ID can't hold alerts back
            OWNER_ON_LINE.add(call_sid)
        if session.verified_guest:
            USERS_ON_LINE.add(user_id)
    elif kind == "error":
        log.warning("relay error call=%s: %s", call_sid, str(msg.get("description"))[:300])
        await session.on_error(str(msg.get("description"))[:300])
    # setup repeats are ignored


async def _listen(session: CallSession, ws: WebSocket) -> None:
    call_sid = session.call_sid
    kept = False
    try:
        while True:
            raw = await ws.receive_text()
            if len(raw) > MAX_MESSAGE_BYTES:
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            msg = {k: v.encode("utf-8", "ignore").decode() if isinstance(v, str) else v for k, v in msg.items()}    # half characters
            try:
                await _heard(session, msg)
            except Exception as e:  # noqa: BLE001 - one message that breaks something must not cost the call
                with contextlib.suppress(Exception):
                    await session.trouble(e, speak=msg.get("type") == "dtmf" or msg.get("type") == "prompt" and msg.get("last", True))
    except WebSocketDisconnect as e:
        if (session.ws is ws and e.code in RECONNECT_CODES and not session.ending and not session.finished
                and get_settings().application_reconnect):
            _detach(session)
            log_event(log, "call_dropped", call=call_sid, code=e.code)
            kept = True
    finally:
        if session.ws is ws and not kept:                # a replaced socket has nothing left to end
            await asyncio.shield(_later(finish(session)))    # written down even if this handler is cancelled


def _forget(session: CallSession) -> None:
    SESSIONS.pop(session.call_sid, None)
    ACTIVE.pop(session.call_sid, None)
    OWNER_ON_LINE.discard(session.call_sid)
    USERS_ON_LINE.discard(session.line_user)
    live.end(session.call_sid)


async def finish(session: CallSession) -> None:
    """The conversation is over: stop its timers, write down the numbers, forget the rest. Once only."""
    if session.finished:
        return
    session.finished = True
    call_sid, call = session.call_sid, session.call
    current = SESSIONS.get(call_sid) is session          # not when a newer conversation took over the call
    if current:
        _forget(session)
    for job in (*session.jobs, *([session.grace] if session.grace is not None else [])):
        job.cancel()
    with contextlib.suppress(Exception):
        await session.close()
    if session.pen is not None:
        with contextlib.suppress(Exception, asyncio.CancelledError):
            await asyncio.wait_for(session.pen, 1)
    m = session.metrics()
    if current:
        # Each on its own: what can't be written now must not keep the rest from being written.
        now = time.time()
        dropped = m["end_reason"] == "caller_hangup" and m["turns"] > 0      # only such a call is worth picking up
        await _written("call", lambda: db.finish_call(call_sid, m["turns"], m["interrupts"], m["p50"], m["p95"], m["end_reason"],
                                                      prefetch_hits=m["prefetch_hits"]))
        if session._trusted and m["turns"] and session.user_id is not None:
            await _written("last call", lambda: db.save_last_call(session.user_id, now))      # "what did I miss?" counts from here
        await _written("resume point", lambda: db.close_resume(
            call_sid, list(dict.fromkeys(reversed(session.discussed)))[:2] if dropped else [], now + get_settings().resume_minutes * 60))
        with contextlib.suppress(Exception):
            await db.save_events(call_sid, session.events)
        if mailer.enabled() and (session.verified_owner or call["mode"] in OWNER_MODES):
            with contextlib.suppress(Exception):
                changes = [mailer.change_line(o["kind"], o["payload"])
                           for o in await db.committed_operations(call_sid)]
                await mailer.send_call_summary({
                    "mode": call["mode"], "seconds": now - call["created_at"], "turns": m["turns"],
                    "interrupts": m["interrupts"], "p50": m["p50"], "symbols": session.discussed,
                    "changes": changes})
    log_event(log, "call_finished", call=call_sid, **m)
