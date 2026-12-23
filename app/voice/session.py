"""One live phone conversation.

Design (V2 plan, section 05/07):
- The receive loop never waits on the LLM. Each reply runs as its own task.
- Every reply belongs to a `generation`. Interrupts and new prompts bump the
  generation first, so tokens from an old reply are dropped by the single writer.
- History keeps what the caller actually HEARD (utteranceUntilInterrupt), not what
  the model generated.
- A separate timer enforces the call length limit even if nobody speaks.
"""
import asyncio
import contextlib
import dataclasses
import hmac
import json
import logging
import statistics
import time

from fastapi import WebSocket

from app.agent.llm import LLM, Turn
from app.agent.prompt import build_system_prompt
from app.agent.i18n import line
from app.agent.speech import SpeechFilter, clean
from app import db
from app.agent import confirm
from app.agent import router as router_mod
from app.agent.router import plan, prefetch
from app.agent.tools import MAX_ALERTS, MAX_HOLDINGS, MAX_WATCHLIST, WRITE_TOOLS, ToolContext, run_tool
from app.config import get_settings
from app.logutil import log_event
from app.privacy import CallerWords
from app.worker.alert_watcher import missed_summary

log = logging.getLogger("session")

HISTORY_TURNS = 12
TURN_TIMEOUT_S = 15.0  # allows a few tool rounds
CANCEL_WAIT_S = 0.5
FALLBACK = "Sorry, I'm having trouble right now. Could you say that again?"
GOODBYE = "I need to wrap up this call now. Thanks for trying StockLens Voice. Goodbye!"

DTMF_WORDS = {"1": "Yes", "2": "No"}

# Call timeline (F8): timings and labels only, never words or digits. Capped per call.
MAX_EVENTS = 300
FIRST_WORDS_TARGET_MS = 3000

# Partial prompts (F9): lookups started while the caller is still talking, reused by the final
# prompt if it asks for the same thing soon after. Market data only (no per-caller data).
PARTIAL_TTL_S = 10.0
EARLY_TOOLS = {"get_quote", "get_market_context", "get_news", "get_week", "compare_stocks"}

PIN_MAX_FAILURES_PER_CALL = 3
PIN_MAX_FAILURES_PER_DAY = 5
DAY = 86_400

GREETINGS = {
    "owner_inbound": ("Hi, this is StockLens Voice, a demo market assistant using simulated data. "
                      "I share information, not investment advice. To manage your own alerts, type your PIN "
                      "on the keypad. Or just ask about a stock."),
    "inbound": ("Hi, this is StockLens Voice, a demo market assistant using simulated data. "
                "I share information, not investment advice. Which stock are you curious about?"),
    "outbound_test": ("Hi, this is StockLens Voice calling for a quick test. "
                      "I share information, not investment advice. Can you hear me okay?"),
}


class CallSession:
    def __init__(self, ws: WebSocket, call_sid: str, mode: str, llm: LLM,
                 user_id: int | None = None, can_call: bool = False,
                 greeting: str | None = None, extra_note: str = "",
                 recent_symbols: list[str] | None = None, pin_entry: bool = False) -> None:
        self.ws = ws
        self.user_id = user_id
        self.call_sid = call_sid
        self.mode = mode
        self.llm = llm
        self.system = build_system_prompt(greeting or GREETINGS.get(mode, GREETINGS["inbound"])) + extra_note
        s = get_settings()
        self.max_turns = s.max_turns
        self.max_seconds = s.max_call_seconds

        self.generation = 0
        self.history: list[Turn] = []
        self.out: asyncio.Queue[tuple[int | None, dict | None]] = asyncio.Queue()
        self.task: asyncio.Task | None = None
        self.reply_turn: dict[int, int] = {}   # generation -> index of its assistant turn
        self.streamed: dict[int, str] = {}     # generation -> text sent so far

        self.turns = 0
        self.interrupts = 0
        self.first_token_ms: list[float] = []
        self.started = time.monotonic()
        self.ending = False
        self.end_reason = "caller_hangup"
        self.last_user_text = CallerWords("")
        self.interrupted_turns: set[int] = set()
        self.info_counts: dict[str, int] = {}
        self.pin_entry, self.pin_digits, self.pin_failures, self.verified_owner = pin_entry, "", 0, False   # Twilio 'info' messages by name (see ws.py)
        self.recent_symbols: list[str] = list(recent_symbols or [])   # alert calls start with the alerted stocks
        self.discussed: list[str] = list(self.recent_symbols)            # for the call summary email
        self.events: list[dict] = []
        self.early: dict[str, tuple[float, asyncio.Task]] = {}
        self.prefetch_hits = 0
        self.event("connected", mode=mode)
        self.tool_ctx = (ToolContext(user_id=user_id, call_sid=call_sid, current_turn=lambda: self.turns,
                                     can_call=can_call, current_text=lambda: self.last_user_text.text)
                         if user_id is not None else None)

    async def _guarded_tool(self, ctx: ToolContext, gen: int, name: str, args: dict) -> dict:
        """A reply cancelled by an interrupt or a newer prompt may still reach a tool call if
        its cancel is slow. It may read, but never change data."""
        if name in WRITE_TOOLS and gen != self.generation:
            log_event(log, "stale_write_blocked", call=self.call_sid, gen=gen, tool=name)
            return {"error": "reply_cancelled"}
        return await run_tool(ctx, name, args)

    def _turn_ctx(self, turn: int, text: str) -> ToolContext:
        """Tool context bound to ONE caller turn. A reply that is still running after the
        caller spoke again (slow cancel after an interrupt) keeps its own turn number and
        words, so it can never treat the newer words as consent."""
        return dataclasses.replace(self.tool_ctx, current_turn=lambda: turn, current_text=lambda: text)

    # ---------------- timeline ----------------

    def event(self, kind: str, **detail) -> None:
        """One timeline entry: milliseconds since the call connected, a label and small numbers.
        Never the caller's words, the model's words or keypad digits."""
        if len(self.events) < MAX_EVENTS:
            self.events.append({"t_ms": round((time.monotonic() - self.started) * 1000), "kind": kind,
                                "detail": detail})

    # ---------------- writer ----------------

    async def writer(self) -> None:
        """The only coroutine that sends on the socket. Drops tokens from stale generations."""
        while True:
            gen, payload = await self.out.get()
            if payload is None:
                return
            if gen is not None and gen != self.generation:
                continue
            await self.ws.send_json(payload)

    def _emit(self, gen: int | None, token: str, last: bool) -> None:
        self.out.put_nowait((gen, {"type": "text", "token": token, "last": last}))

    # ---------------- history ----------------

    def _add(self, role: str, text: str) -> int:
        # Keep roles alternating: merge consecutive turns of the same role.
        if self.history and self.history[-1].role == role:
            self.history[-1].text += " " + text
        else:
            self.history.append(Turn(role, text))
        return len(self.history) - 1

    def _window(self) -> list[Turn]:
        window = self.history[-HISTORY_TURNS:]
        while window and window[0].role != "user":
            window = window[1:]
        return window

    # ---------------- turn handling ----------------

    async def _stop_current(self) -> bool:
        """Cancel the running reply (if any). Returns True if it was still running."""
        task, self.task = self.task, None
        if not task or task.done():
            return False
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError, Exception):
            await asyncio.wait_for(task, CANCEL_WAIT_S)
        return True

    async def on_prompt(self, text: str) -> None:
        text = (text or "").strip()
        if self.ending or not text:
            return
        prev_gen = self.generation
        self.generation += 1                      # invalidate first
        was_running = await self._stop_current()
        if was_running and self.streamed.get(prev_gen):
            # Caller started a new turn while we were still talking without an interrupt event.
            self._add("assistant", self.streamed[prev_gen] + " (cut off)")
        if confirm.classify_goodbye(text):
            # A clear farewell: close politely without the model. An open proposal is simply never
            # answered, so nothing is saved by saying goodbye.
            self.event("goodbye")
            await self.end("caller_goodbye")
            return
        self.turns += 1
        if self.turns > self.max_turns:
            await self.end("turn_limit")
            return
        self._add("user", text)
        self.last_user_text = CallerWords(text)
        self.event("caller_spoke", words=len(text.split()), turn=self.turns)
        gen = self.generation
        self.task = asyncio.create_task(self._respond(gen, text, self.turns))

    async def on_dtmf(self, digit: str | None) -> None:
        """Keypad answer: 1 = yes, 2 = no. Handled as the caller's turn with that word, so
        every rule for a spoken answer applies unchanged (very next turn only, read-back not
        cut off, nothing waiting = nothing saved). Other keys are ignored and do not use up
        the turn, so a slip of the finger doesn't make an open question go stale."""
        if self._pin_open():
            await self._pin_key((digit or "").strip())
            return
        word = DTMF_WORDS.get((digit or "").strip())
        if word is None or self.ending:
            return
        log_event(log, "dtmf", call=self.call_sid, answer=word.lower())
        self.event("keypad", answer=word.lower())
        await self.on_prompt(word)

    # ---------------- owner PIN ----------------

    def _pin_open(self) -> bool:
        """PIN keys are read only on a call from OWNER_PHONE, before the caller's first spoken
        words, until it succeeds or fails PIN_MAX_FAILURES_PER_CALL times."""
        return (self.pin_entry and not self.verified_owner and self.turns == 0 and not self.ending
                and self.pin_failures < PIN_MAX_FAILURES_PER_CALL and bool(get_settings().owner_pin))

    async def _pin_key(self, key: str) -> None:
        if key == "*":
            self.pin_digits = ""
        elif key == "#":
            if self.pin_digits:
                await self._pin_submit()
        elif len(key) == 1 and key.isdigit():
            self.pin_digits = (self.pin_digits + key)[:8]
            if len(self.pin_digits) >= len(get_settings().owner_pin):
                await self._pin_submit()

    async def _pin_submit(self) -> None:
        """Never logs the digits. Constant-time comparison."""
        s = get_settings()
        typed, self.pin_digits = self.pin_digits, ""
        if await db.rate_count("pin:fail", DAY) >= PIN_MAX_FAILURES_PER_DAY:
            self.pin_failures = PIN_MAX_FAILURES_PER_CALL
            log_event(log, "pin_locked", call=self.call_sid)
            self.event("pin", result="locked")
            await self._say(line("pin_locked"))
            return
        if hmac.compare_digest(typed.encode(), s.owner_pin.encode()):
            self.verified_owner = True
            uid = await db.owner_user(s.owner_phone)
            self._become_owner(uid)
            log_event(log, "pin_ok", call=self.call_sid)
            self.event("pin", result="ok")
            text = await self._with_missed(uid)
            if await self.apply_prefs(uid):
                text = text.replace("PIN accepted.", "PIN accepted. Welcome back.", 1)
            await self._say(text)
            return
        await db.rate_record("pin:fail")
        self.pin_failures += 1
        log_event(log, "pin_failed", call=self.call_sid, failures=self.pin_failures)
        self.event("pin", result="wrong")
        if self.pin_failures >= PIN_MAX_FAILURES_PER_CALL:
            await self._say(line("pin_closed"))
        else:
            await self._say(line("pin_wrong"))

    async def apply_prefs(self, user_id: int) -> bool:
        """The owner's saved preferences (G5). Only called once the caller is known to be the owner."""
        pref = await db.get_pref(user_id)
        if not pref:
            return False
        if pref["brevity"] == "brief":
            self.system += "\nThe owner prefers brief answers: reply in one short sentence whenever you can."
        if pref["favorite"]:
            self.system += f"\nThe owner's default stock is {pref['favorite']}; use it when they name none."
            if not self.recent_symbols:
                self.recent_symbols = [pref["favorite"]]
        return True

    async def _with_missed(self, user_id: int) -> str:
        """The PIN line, led by any alert call the owner missed in the last day (said once)."""
        missed = await db.unheard_missed(user_id, time.time() - DAY)
        if not missed:
            return line("pin_ok")
        await db.mark_missed_heard([m["id"] for m in missed])
        self.recent_symbols = list(dict.fromkeys(m["symbol"] for m in missed))
        self.discussed += self.recent_symbols
        self.system += ("\nRight after the PIN, the owner heard about alert calls they missed earlier today: "
                        + missed_summary([m["detail"] for m in missed]))
        log_event(log, "missed_alerts_read", call=self.call_sid, count=len(missed))
        return line("pin_ok_missed").format(missed=missed_summary([m["detail"] for m in missed]))

    def _become_owner(self, user_id: int) -> None:
        self.user_id = user_id
        self.tool_ctx = ToolContext(user_id=user_id, call_sid=self.call_sid, current_turn=lambda: self.turns,
                                    can_call=True, current_text=lambda: self.last_user_text.text)
        self.system += ("\nThe caller typed the owner's PIN: this is the owner. Their alerts are real and "
                        "will place calls to their phone.")

    async def _say(self, text: str) -> None:
        """A fixed line from the server (not the model)."""
        gen, spoken = self.generation, clean(text)
        self._emit(gen, spoken, False)
        self._emit(gen, "", True)
        self._add("assistant", spoken)

    def _late_interrupt(self) -> bool:
        """Twilio doesn't promise that the 'interrupt' for the agent's old reply arrives before
        the 'prompt' with the caller's new words. If the current reply hasn't said a word yet,
        the caller can't be talking over it: the interrupt is about the reply before."""
        return (not self.streamed.get(self.generation)
                and len(self.history) >= 2 and self.history[-1].role == "user"
                and self.history[-2].role == "assistant")

    async def on_interrupt(self, heard: str) -> None:
        heard = (heard or "").strip()
        if self._late_interrupt():
            await self._interrupt_previous_reply(heard)
            return
        prev_gen = self.generation
        self.generation += 1                      # writer now drops prev_gen tokens
        self.interrupts += 1
        self.event("interrupt", heard_words=len(heard.split()), turn=self.turns)
        # The caller cut this turn's reply short, so any change it proposed was not heard in
        # full. Its proposals are cancelled when the next turn starts (by then a DB write that
        # was already running in a worker thread has landed, so it is cancelled too).
        self.interrupted_turns.add(self.turns)
        was_running = await self._stop_current()
        note = " (interrupted by caller)"
        if prev_gen in self.reply_turn and not was_running:
            # Reply finished generating but was still being spoken: keep only what was heard.
            idx = self.reply_turn[prev_gen]
            if idx < len(self.history) and self.history[idx].role == "assistant":
                self.history[idx].text = (heard + note) if heard else "(caller interrupted right away)"
        elif heard:
            self._add("assistant", heard + note)
        # If nothing was heard, don't pretend the caller heard the generated text.

    def _said_yes_to_a_question(self, text: str) -> bool:
        """A bare yes, right after a reply the caller heard to the end and that ended with a question."""
        if confirm.classify(text) != "yes" or len(self.history) < 2:
            return False
        prev = self.history[-2]
        return prev.role == "assistant" and prev.text.rstrip().endswith("?")

    async def _interrupt_previous_reply(self, heard: str) -> None:
        """A late interrupt: keep only what the caller heard of the previous reply, then answer
        the current words again with that history. Restarting (instead of letting the reply
        that already started go on) keeps the consent rules exact: a change the previous reply
        proposed was cut off, so this turn's "yes" must not save it."""
        self.interrupts += 1
        self.interrupted_turns.add(self.turns - 1)
        note = " (interrupted by caller)"
        self.history[-2].text = (heard + note) if heard else "(caller interrupted right away)"
        log_event(log, "late_interrupt", call=self.call_sid, gen=self.generation)
        self.event("late_interrupt", heard_words=len(heard.split()), turn=self.turns - 1)
        if self.ending:
            return
        self.generation += 1
        await self._stop_current()
        gen = self.generation
        self.task = asyncio.create_task(self._respond(gen, self.last_user_text.text, self.turns))

    # ---------------- partial prompts ----------------

    @staticmethod
    def _key(name: str, args: dict) -> str:
        return name + json.dumps(args, sort_keys=True)

    async def on_partial(self, text: str) -> None:
        """Words while the caller is still talking. Start the market lookups they make obvious;
        never a turn, never an interrupt, never a write."""
        if self.ending or self.tool_ctx is None:
            return
        calls = [(n, a) for n, a in plan(text or "", self.recent_symbols) if n in EARLY_TOOLS]
        now = time.monotonic()
        calls = [(n, a) for n, a in calls
                 if not (self._key(n, a) in self.early and now - self.early[self._key(n, a)][0] < PARTIAL_TTL_S)]
        if not calls:
            return
        ctx = dataclasses.replace(self.tool_ctx, scenario=await db.active_overrides())
        for n, a in calls:
            self.early[self._key(n, a)] = (now, asyncio.create_task(router_mod.run_tool(ctx, n, a)))

    def _take_early(self, calls: list[tuple[str, dict]]) -> dict[str, asyncio.Task]:
        now = time.monotonic()
        ready = {}
        for n, a in calls:
            hit = self.early.pop(self._key(n, a), None)
            if hit is not None and now - hit[0] < PARTIAL_TTL_S:
                ready[self._key(n, a)] = hit[1]
        self.prefetch_hits += len(ready)
        return ready

    def _drop_early(self) -> None:
        """Guesses are for one turn: whatever the final words didn't use is dropped."""
        for _, task in self.early.values():
            if not task.done():
                task.cancel()
        self.early.clear()

    async def _answer_pending(self, text: str, turn: int) -> str | None:
        """If a change is waiting and the caller gave a clear yes/no, apply it here."""
        if self.tool_ctx is None:
            return None
        # A proposal is answerable only on the very next turn; drop older ones first, so a
        # later "yes" (to "want the news?") can't be taken as consent to it.
        await db.cancel_stale_operations(self.tool_ctx.user_id, self.call_sid, turn)
        await db.cancel_turn_operations(self.tool_ctx.user_id, self.call_sid,
                                        sorted(t for t in self.interrupted_turns if t < turn))
        answer = confirm.classify(text)
        if answer is None:
            return None
        op = await db.pending_operation(self.tool_ctx.user_id, self.call_sid)
        if op is None:
            return None
        if answer == "no":
            await db.cancel_operation(op["id"], self.tool_ctx.user_id, self.call_sid)
            status = "cancelled"
        else:
            status, _ = await db.commit_operation(op["id"], self.tool_ctx.user_id, self.call_sid,
                                                  turn, MAX_ALERTS, MAX_WATCHLIST, MAX_HOLDINGS)
        log_event(log, "confirmation", call=self.call_sid, answer=answer, status=status)
        self.event("confirmation", answer=answer, status=status)
        if status == "committed":
            return confirm.describe(op["kind"], op["payload"], self.tool_ctx.can_call)
        return confirm.reply(status)

    async def _respond(self, gen: int, text: str = "", turn: int | None = None) -> None:
        turn = self.turns if turn is None else turn
        t0 = time.perf_counter()
        filt = SpeechFilter()
        sent: list[str] = []
        self.streamed[gen] = ""

        def emit(text: str, measured: bool = True) -> None:
            if not text:
                return
            if measured and not sent and text.strip():
                ms = (time.perf_counter() - t0) * 1000
                self.first_token_ms.append(ms)
                log_event(log, "first_token", call=self.call_sid, gen=gen, ms=round(ms))
                self.event("first_words", ms=round(ms), turn=turn, **({"over": True} if ms > FIRST_WORDS_TARGET_MS else {}))
            sent.append(text)
            self.streamed[gen] = "".join(sent)
            self._emit(gen, text, False)

        try:
            direct = await self._answer_pending(text, turn)
            if direct is not None:
                if gen != self.generation:
                    return
                spoken = clean(direct)
                emit(spoken)
                self._emit(gen, "", True)
                self.reply_turn[gen] = self._add("assistant", spoken)
                return
            system = self.system
            if self.tool_ctx is not None:
                op = await db.pending_operation(self.tool_ctx.user_id, self.call_sid)
                if op is not None:
                    # History keeps only text, so tell the model a change is already waiting;
                    # otherwise it proposes the same change again and asks twice.
                    system += ("\nA change is waiting for the caller's answer: "
                               + confirm.pending_summary(op["kind"], op["payload"])
                               + ". If the caller clearly agrees now, call confirm_pending. If you need to ask again, "
                               "call the propose tool again with the same values, then ask.")
            async with asyncio.timeout(TURN_TIMEOUT_S):
                if self.tool_ctx is not None:
                    # Demo market events apply to every call, so an alert call and its
                    # follow-up questions quote the same numbers.
                    self.tool_ctx.scenario = await db.active_overrides()
                    turn_ctx = self._turn_ctx(turn, text)
                    calls = plan(text, self.recent_symbols)
                    if not calls and self.mode in ("alert", "briefing") and self.turns == 1 \
                            and confirm.classify(text) == "yes":
                        # The alert and briefing greetings end by offering a market comparison; a bare
                        # "yes" to it should fetch that comparison right away.
                        calls = [("get_market_context", {"symbol": sym}) for sym in self.recent_symbols[:2]]
                    speculative = False
                    if not calls and self.recent_symbols and self._said_yes_to_a_question(text):
                        # "Want the headlines or the market comparison?" -> "Yes": fetch both
                        # now, so the answer takes one model round trip instead of two.
                        sym = self.recent_symbols[0]
                        calls = [("get_market_context", {"symbol": sym}), ("get_news", {"symbol": sym})]
                        speculative = True
                    if calls:
                        ready = self._take_early(calls)
                        system += await prefetch(turn_ctx, calls, speculative, ready)
                        syms = [v for _, a in calls for k, v in a.items() if k.startswith("symbol")]
                        self.recent_symbols = list(dict.fromkeys(syms)) or self.recent_symbols
                        self.discussed += syms
                        log_event(log, "prefetch", call=self.call_sid, gen=gen, tools=[n for n, _ in calls],
                                  early=len(ready))
                        if ready:
                            self.event("prefetch_hit", tools=len(ready), turn=turn)
                    self._drop_early()
                tools = (lambda name, args, c=turn_ctx, g=gen: self._guarded_tool(c, g, name, args)) \
                    if self.tool_ctx else None
                async for chunk in self.llm.stream(system, self._window(), tools):
                    if gen != self.generation:
                        return
                    emit(filt.feed(chunk))
                emit(filt.flush())
            if not sent:
                emit(line("fallback"), measured=False)
            self._emit(gen, "", True)
            self.reply_turn[gen] = self._add("assistant", "".join(sent).strip())
            self.event("reply_done", turn=turn)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # timeout or model error: say something, keep the call alive
            log.warning("reply failed call=%s gen=%s err=%s", self.call_sid, gen, str(e)[:200])
            if gen == self.generation:
                if not sent:
                    emit(line("fallback"), measured=False)
                self._emit(gen, "", True)
                self.reply_turn[gen] = self._add("assistant", "".join(sent).strip() or line("fallback"))

    # ---------------- limits & shutdown ----------------

    async def call_timer(self) -> None:
        await asyncio.sleep(self.max_seconds)
        await self.end("time_limit")

    async def end(self, reason: str) -> None:
        if self.ending:
            return
        self.ending = True
        self.end_reason = reason
        self.generation += 1
        await self._stop_current()
        self._emit(None, line("goodbye_caller" if reason == "caller_goodbye" else "goodbye"), True)
        self.out.put_nowait((None, {"type": "end", "handoffData": json.dumps({"reason": reason})}))

    def metrics(self) -> dict:
        ft = sorted(self.first_token_ms)
        p50 = statistics.median(ft) if ft else None
        p95 = ft[min(len(ft) - 1, int(round(0.95 * (len(ft) - 1))))] if ft else None
        return {"turns": self.turns, "interrupts": self.interrupts,
                "p50": round(p50, 1) if p50 is not None else None,
                "p95": round(p95, 1) if p95 is not None else None,
                "end_reason": self.end_reason, "info_messages": dict(self.info_counts),
                "prefetch_hits": self.prefetch_hits}

    async def close(self) -> None:
        self.generation += 1
        await self._stop_current()
        self._drop_early()
        if not self.events or self.events[-1]["kind"] != "ended":
            self.event("ended", reason=self.end_reason, turns=self.turns)
        self.out.put_nowait((None, None))
