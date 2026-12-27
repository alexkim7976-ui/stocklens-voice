"""ConversationRelay WebSocket endpoint."""
import asyncio
import contextlib
import json
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

import time

from app import db, live, mailer
from app.config import get_settings
from app.logutil import log_event
from app.security import websocket_signature_ok
from app.voice.session import OPENINGS, SESSIONS, CallSession, judge_greeting, phone_blocker, resume_greeting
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
ACTIVE: dict[str, WebSocket] = {}  # call_sid -> live socket (one lease per call)


async def _warm(warm, system: str) -> None:
    """Best effort: a slow or failing warm-up must never affect the call."""
    try:
        await asyncio.wait_for(warm(system), WARM_TIMEOUT_S)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        log.info("warm-up failed: %s", str(e)[:200])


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
    call = await db.get_call(call_sid) if setup.get("type") == "setup" else None
    if (call is None or call["ended_at"] is not None
            or setup.get("accountSid") != get_settings().twilio_account_sid):
        log.warning("ws rejected: unknown call or account")
        await ws.close(code=1008)
        return

    # 3) One live socket per call: a reconnect replaces the old one.
    old = ACTIVE.get(call_sid)
    if old is not None:
        with contextlib.suppress(Exception):
            await old.close(code=1000)
    ACTIVE[call_sid] = ws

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
    session = CallSession(ws, call_sid, call["mode"], ws.app.state.llm, user_id=user_id,
                          can_call=call["mode"] in OWNER_MODES or (call["mode"] == "guest_alert" and bool(caller)),
                          caller=caller, twilio=ws.app.state.twilio, attested=bool(call.get("attested")),
                          is_owner=call["mode"] in OWNER_MODES, resumed=bool(resumed),
                          pin_entry=call["mode"] == "owner_inbound",
                          greeting=greeting, extra_note=note, recent_symbols=symbols, alerts=alerts,
                          opening=OPENINGS.get(call["mode"]) if call.get("screening") == 1 else None)
    if call["mode"] in OWNER_MODES:
        await session.apply_prefs(user_id)
    if call["mode"] == "judge_inbound":           # the code was typed at /voice/judge-gate
        session.judge = True
        session.judge_offer = await phone_blocker(caller, ws.app.state.twilio) is None
    warm = getattr(ws.app.state.llm, "warm", None)
    warmer = asyncio.create_task(_warm(warm, session.system)) if warm and get_settings().llm_warmup else None
    writer = asyncio.create_task(session.writer())
    timer = asyncio.create_task(session.call_timer())
    quiet = asyncio.create_task(session.silence_watch())
    screen = asyncio.create_task(session.screen_watch()) if session.held is not None else None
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
            # setup repeats and info messages are ignored
    except WebSocketDisconnect:
        pass
    finally:
        if ACTIVE.get(call_sid) is ws:
            OWNER_ON_LINE.discard(call_sid)
            USERS_ON_LINE.discard(user_id)
            live.end(call_sid)
        timer.cancel()
        quiet.cancel()
        if screen is not None:
            screen.cancel()
        if SESSIONS.get(call_sid) is session:
            SESSIONS.pop(call_sid, None)
        if warmer is not None:
            warmer.cancel()
        await session.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(writer, 1)
        m = session.metrics()
        if ACTIVE.get(call_sid) is ws:  # a replaced (reconnected) socket doesn't close the call
            ACTIVE.pop(call_sid, None)
            await db.finish_call(call_sid, m["turns"], m["interrupts"], m["p50"], m["p95"], m["end_reason"],
                                 prefetch_hits=m["prefetch_hits"])
            # Only a call that just stopped is worth picking up, not one that said goodbye.
            dropped = m["end_reason"] == "caller_hangup" and m["turns"] > 0
            await db.close_resume(call_sid, list(dict.fromkeys(reversed(session.discussed)))[:2] if dropped else [],
                                  time.time() + get_settings().resume_minutes * 60)
            with contextlib.suppress(Exception):
                await db.save_events(call_sid, session.events)
            if mailer.enabled() and (session.verified_owner or call["mode"] in OWNER_MODES):
                changes = [mailer.change_line(o["kind"], o["payload"])
                           for o in await db.committed_operations(call_sid)]
                await mailer.send_call_summary({
                    "mode": call["mode"], "seconds": time.time() - call["created_at"], "turns": m["turns"],
                    "interrupts": m["interrupts"], "p50": m["p50"], "symbols": session.discussed,
                    "changes": changes})
        log_event(log, "call_finished", call=call_sid, **m)
