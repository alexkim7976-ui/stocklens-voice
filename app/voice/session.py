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
import re
import secrets
import statistics
import time
from collections.abc import AsyncIterator

from fastapi import WebSocket

from app.agent.glossary import asked_term, lookup
from app.agent.llm import FILLER, LLM, ON_BACKUP, Turn
from app.agent.prompt import build_system_prompt
from app.agent.i18n import line
from app.agent.numbers import Facts, NumberGuard
from app.receipt import Receipt, kept as kept_spoken, spoken as receipt_spoken
from app.agent.promises import PromiseGuard
from app.agent.speech import SpeechFilter, clean
from app import behind, db, fiction, judges, live, safewords
from app.agent import confirm
from app.agent import router as router_mod
from app.agent.router import find_symbols, plan, prefetch
from app.market.mock import NAMES, STOCKS, MockMarket
from app.agent.tools import (DEMO_EVENT_S, TOOL_TIMEOUT_S, MAX_ALERTS, MAX_HOLDINGS, MAX_WATCHLIST, WRITE_TOOLS, ToolContext, alert_condition,
                             day_story, run_tool)
from app.config import get_settings
from app.logutil import brief, log_event, survived
from app.privacy import CallerWords, PhoneNumber
from app.voice import guide, hints, optouts, practice
from app.voice.draft import Draft, same_words
from app.voice.twiml import stt_hints
from app.worker.alert_watcher import alert_greeting, missed_summary, quiet_for_phone

log = logging.getLogger("session")

HISTORY_TURNS = 12
_INDEX = {"SPY": "the S and P 500", "QQQ": "the Nasdaq 100"}
TROUBLES_MAX = 3        # errors in a row, with nothing that worked in between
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
    "owner_inbound": ("Hi, this is StockLens Voice, an AI demo assistant using simulated market data. "
                      "I share information, not investment advice. To manage your own alerts, type your PIN "
                      "on the keypad. Or just ask about a stock."),
    "inbound": ("Hi, this is StockLens Voice, an AI demo assistant using simulated market data. "
                "I share information, not investment advice. Ask me about a stock. Say: show me, to hear what an "
                "alert call is like. Or press 0 for a keypad menu."),
    "outbound_test": ("Hi, this is StockLens Voice calling for a quick test. "
                      "I share information, not investment advice. Can you hear me okay?"),
}


# The first words of a call we place, said the moment it is picked up. They say who is calling and
# nothing private, because a voicemail box may be listening; the rest waits for the verdict.
OPENINGS = {
    "alert": "Hi, this is StockLens Voice, an AI assistant, with the stock alert you asked for.",
    "guest_alert": "Hi, this is StockLens Voice, an AI assistant, with the stock alert you asked for.",
    "briefing": "Hello, this is StockLens Voice, an AI assistant, with your market briefing.",
}
_INTRO = re.compile(r"^(StockLens demo alert|[^.]*this is your StockLens demo briefing)\. ")
SCREEN_MAX_S = 8.0           # no verdict by then: go on, as for "unknown"
SESSIONS: dict[str, "CallSession"] = {}      # call_sid -> live conversation, for Twilio's verdict

CALL_LATER_MIN = (2, 180)
ANOTHER_PCT = (1, 50)        # "another N percent", the same range as an ordinary alert
_NEWS = re.compile(r"^.*?simulated data.*?[.!?](?= )(?: Press 9[^.]*\.)?")      # why we called, up to its full stop
SAFE_WORDS_WAIT_S = 1.0
DOUBLE_ANSWER_S = 1.2       # the same yes or no again within this time is the same answer
RECAP_WAIT_S, RECAP_MAX = 1.0, 2       # the line before the goodbye: how long to look, how many things to name
SAFE_WORDS_SAID = "(The server told the caller their safe words.)"
BIG_MOVE_PCT = 1.0           # worth a mention in "what did I miss?"
KEY_STOCKS = ("NVDA", "AAPL", "TSLA", "MSFT", "AMZN", "META", "GOOGL", "AMD")      # keys 1 to 8
KEY_SIZES = {"1": ("down", 3), "2": ("down", 5), "3": ("down", 10), "4": ("up", 3), "5": ("up", 5), "6": ("up", 10)}
# An answer started while the caller is still talking (app/voice/draft.py): only after the words stood still
# for a moment, and not too often, because a wrong guess costs a model request.
DRAFT_SETTLE_S, DRAFTS_PER_TURN, DRAFTS_PER_CALL = 0.15, 2, 30
DRAFT_MIN_WORDS = 3
HOLD_MAX_S = 120.0           # "hold on": how long it waits quietly before it asks
CATCH_UP_DAYS = 7            # how far back, at most
SLOW_NOTE = """
The caller asked you to speak slowly. One short sentence with one fact, two sentences at most."""
_FAREWELL = re.compile(r"(?:\b(?:good)?bye(?: for now)?|\bhave a (?:great|good|nice|wonderful) (?:day|evening|night|one)|\btake care)[.!]*\s*$", re.I)
MISTAKES = ("mistake_number", "mistake_advice", "mistake_card")
MAX_ANSWER_CHARS = 3_000          # about three minutes of talking
SPEED_ERROR_S = 10.0         # Twilio's refusal of a new voice comes within this time, or it was accepted
_VOICE_ONLY = re.compile(r"voice|tts", re.I)
_HINT_ERROR = re.compile(r"hint|transcription|speech ?model|stt", re.I)
_VOICE_ERROR = re.compile(r"voice|provider|config|parameter|language", re.I)
PLAIN_NOTE = """
The caller asked for everyday words, until they say otherwise. One short sentence, two at most, with words a
twelve-year-old knows. Say what a market word means instead of using it ("the whole market" for an index, "similar
companies" for a sector). Do not work out new numbers: use the ones the tools give. All other rules stay the same rules."""

CODE_DIGITS = 6
CODE_TRIES = 3
CODES_PER_NUMBER_PER_DAY = 3
JUDGE_DEMO = ("NVDA", -6.2, 5.0)          # the stock, its simulated move, and the alert's threshold
JUDGE_DEMO_S = DEMO_EVENT_S
OPT_OUT_DAYS = 30            # a number that opted out gets no codes for this long
VERIFY_TIMEOUT_S = 8.0
_SPOKEN_CODE = re.compile(r"(?:(?:it's|its|it is|the|my|code|is|um|uh|okay|ok)\s+)*(\d(?:[\s,.-]*\d){5})\W*", re.I)


OPTED_OUT = {"error": "opted_out", "message": "This phone asked not to be called, so I can't set that up."}


async def phone_blocker(caller: PhoneNumber, twilio) -> dict | None:
    """Why this caller can't verify a phone, or None if they can."""
    s = get_settings()
    if not s.twilio_verify_service_sid or twilio is None:
        return {"error": "not_available", "message": "In this demo, only the owner's phone gets alert calls."}
    if not caller.identifies_one_caller:
        return {"error": "no_number", "message": "This only works when calling from a real phone that shows its number."}
    if not caller.may_be_called(s.allowed_countries):
        return {"error": "country_not_allowed", "message": "Alert calls aren't available in this phone's country yet."}
    if optouts.stopped(caller) or await db.opted_out(caller.opt_keys, time.time() - OPT_OUT_DAYS * DAY):
        return OPTED_OUT
    return None


async def judge_greeting(caller: PhoneNumber, twilio) -> str:
    """What a judge hears once the code is right: the offer of a call, if this phone can get one."""
    return line("judge_ok" if await phone_blocker(caller, twilio) is None else "judge_tips")


def resume_greeting(symbols: list[str]) -> str:
    names = " and ".join(NAMES[s] for s in symbols)
    return clean(f"Welcome back to StockLens Voice. It's simulated data, not investment advice. We were talking about "
                 f"{names}. Want to pick up there?")


# A slow model answer: seconds of silence before each sign of life, and what is said.
NUDGE_AFTER_S = (2.5, 8.0)
NUDGE_LINES = ("slow_1", "slow_2")

SPEAKING_CAP_S = 60.0     # if Twilio's "agent stopped speaking" never arrives


_LOST = re.compile(
    r"\b(?:didn't|did not|couldn't|could not) (?:quite |really )?(?:catch|understand|hear|make out|get that)\b"
    r"|\b(?:could|can) you (?:please )?(?:repeat|rephrase|say) (?:that|it)\b|\bnot sure (?:what|which)\b", re.I)


def not_understood(reply: str) -> bool:
    """The answer says, in its first sentences, that the caller wasn't understood. (Our own apology for a
    broken model doesn't count: that is not about the caller.)"""
    return not reply.startswith(line("fallback")[:24]) and bool(_LOST.search(re.split(r"(?<=[.!?]) ", reply + " ")[0]
                                                               if not reply.lower().startswith(("sorry", "i'm sorry", "i’m sorry"))
                                                               else reply[:120]))


# A last sentence that yes answers: "Want the news?", but not "Which stock?"
_YES_NO = re.compile(r"(?:^|[.!?] )(?:want|should|shall|would|do|does|did|is|are|can|could|will)\b[^.!?]*\?$", re.I)


def _alert_words(a: dict) -> str:
    """A saved alert's condition, for reading out."""
    if a["kind"] == "earnings":
        return f"{a['symbol']} is about to report earnings"
    return alert_condition({"symbol": a["symbol"], "direction": a["direction"], "threshold_pct": a["threshold_pct"],
                            "target_price": a["target_price"] if a["kind"] == "price" else None,
                            "versus": "market" if a["kind"] == "relative" else None})


def _how_long_ago(seconds: float) -> str:
    if seconds < 90:
        return "about a minute ago"
    if seconds < 55 * 60:
        return f"about {round(seconds / 60)} minutes ago"
    hours = max(1, round(seconds / 3600))
    return "about an hour ago" if hours == 1 else f"about {hours} hours ago"


def speech_seconds(text: str) -> float:
    """Roughly how long the text takes to say, for when Twilio's speaker events don't arrive."""
    return len(text.split()) / 2.5


class CallSession:
    def __init__(self, ws: WebSocket, call_sid: str, mode: str, llm: LLM,
                 user_id: int | None = None, can_call: bool = False,
                 greeting: str | None = None, extra_note: str = "",
                 recent_symbols: list[str] | None = None, pin_entry: bool = False,
                 is_owner: bool = False, resumed: bool = False,
                 caller: PhoneNumber | None = None, twilio=None, attested: bool = False,
                 opening: str | None = None, alerts: list[dict] | None = None) -> None:
        self.ws = ws
        self.unsent: tuple | None = None       # taken from the queue, not yet handed to a working socket
        self.detached = False                  # the socket broke and Twilio may be coming back (ws.py)
        self.finished = False
        self.pen: asyncio.Task | None = None       # the writer, one per socket
        self.grace: asyncio.Task | None = None     # ends the call if nobody comes back
        self.jobs: list[asyncio.Task] = []         # timers that belong to the call, not to a socket
        self.call: dict = {}                       # its row in the database when it connected
        self.line_user = user_id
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
        self.facts = Facts(lambda: self.tool_ctx.scenario if self.tool_ctx else {})      # what the model's numbers are checked against
        self.proposal: tuple[int, str] | None = None               # the turn that proposed a change, and the change in words
        self.answered: tuple[str, float, int, int] | None = None   # the last yes or no: when, in which turn, answered by which reply
        self.unanswered = -1                                       # the last turn whose answer was lost to an error of ours
        self.troubles = 0                                          # errors in a row
        self.speechless = 0                                        # answers in a row the model couldn't give
        self.closed_turn = 0                                       # the last turn that saved or dropped a change
        self.told: tuple[int, str] = (0, "")                       # the last answered turn, and what was really said in it
        self.info_counts: dict[str, int] = {}
        self.pin_entry, self.pin_digits, self.pin_failures, self.verified_owner = pin_entry, "", 0, False   # Twilio 'info' messages by name (see ws.py)
        self.recent_symbols: list[str] = list(recent_symbols or [])   # alert calls start with the alerted stocks
        self.saved_symbols = list(self.recent_symbols)
        self.discussed: list[str] = list(self.recent_symbols)            # for the call summary email
        self.receipt = Receipt()                               # what the server did on this call, as counts
        self.events: list[dict] = []
        self.early: dict[str, tuple[float, asyncio.Task]] = {}
        self.prefetch_hits = 0
        self.event("connected", mode=mode)
        self.resumed = resumed
        self.caller, self.twilio = caller or PhoneNumber(None), twilio
        self.code_entry, self.code_digits, self.code_failures = False, "", 0
        self.verified_guest = False
        self.stopped = False                   # "stop calling me" on this call
        self.attested = attested               # the phone network vouched for the caller ID
        # The judges' tour: typing the code, then the offer to text this phone.
        self.judge, self.judge_entry, self.judge_offer = False, False, False
        self.judge_digits, self.judge_failures = "", 0
        self.alerts = list(alerts or [])       # what this alert call is about, for "call me back later"
        self.private_words: list[str] = []     # safe words said on this call, kept from the model
        self.on_hold, self.hold_until, self.hold_since = False, 0.0, 0.0      # "hold on" ... "I'm back"
        self.draft: Draft | None = None        # an answer started early, waiting for the final words
        self.draft_timer: asyncio.Task | None = None
        self.drafts, self.turn_drafts = 0, 0
        self.hints, self.hints_sent, self.can_hint = stt_hints(), 0.0, True      # what the recognizer was told to expect
        self.lost = 0                          # answers in a row that said "I didn't catch that"
        self.practice: list | None = None                      # [script, pushed once]: what the caller says now goes nowhere
        self.practices, self.mistakes, self.keys_off_until, self.asked_again = 0, 0, 0.0, 0
        self.staged: set[int] = set()                          # replies the model must not hear about, not even half of one
        self.guided, self.tried, self.offered = False, set(), set()      # "what can you do?": what they tried, what was suggested
        self.new_step, self.tip, self.tips = False, "", 0
        self.repeats = 0                       # times in a row the caller asked to hear it again
        self.menu: dict[str, str | tuple] = {}     # what each key stands for, for the very next answer
        self.menu_text = ""
        self.uses_keys = False                 # they opened the keypad menu and haven't spoken since
        self.keyed: tuple | None = None        # what the last key asked for, done by the server itself
        self.tool_gen = -1                     # the last reply that used a tool
        self.slow, self.can_slow, self.speed_sent = False, bool(s.voice_slow), 0.0      # "speak slower"
        self.plain = False                     # "explain it simply": everyday words for the rest of the call
        self.pressed = False                   # a key was pressed: a person is on the line
        # What "say that again" repeats: the last reply that was finished, or the greeting.
        said = clean(greeting or GREETINGS.get(mode, GREETINGS["inbound"]))
        # The opening already said who is calling, so the rest starts at the news.
        self.held: str | None = _INTRO.sub("", said) if opening else None         # waits until a person is on the line
        self.last_reply: str | None = opening or said
        self.greeted = self.last_reply if mode not in OPENINGS else None     # nothing to come back to after "hold on"
        self.silence_s: float = s.silence_seconds
        self.silence_asked = False
        self.nudge_s: tuple[float, ...] = NUDGE_AFTER_S
        self.speaking_since: float | None = None
        self.quiet_since = time.monotonic() + speech_seconds(self.last_reply)   # may be in the future
        self.tool_ctx = (ToolContext(user_id=user_id, call_sid=call_sid, current_turn=lambda: self.turns,
                                     can_call=can_call, is_owner=is_owner, phone_blocker=self._phone_blocker, current_text=lambda: self.last_user_text.text,
                                     facts=self.facts)
                         if user_id is not None else None)
        self.facts.heard(said)
        for a in self.alerts:
            self.facts.alert(a)

    async def _guarded_tool(self, ctx: ToolContext, gen: int, name: str, args: dict) -> dict:
        """A reply cancelled by an interrupt or a newer prompt may still reach a tool call if
        its cancel is slow. It may read, but never change data."""
        if name in WRITE_TOOLS and gen != self.generation:
            log_event(log, "stale_write_blocked", call=self.call_sid, gen=gen, tool=name)
            return {"error": "reply_cancelled"}
        t0, self.tool_gen = time.perf_counter(), max(gen, self.tool_gen)
        result = await run_tool(ctx, name, fiction.args_from_fiction(args))
        if gen == self.generation:
            if name == "confirm_pending" and result.get("status") == "committed":
                self._chime()
            if result.get("status") == "awaiting_caller_confirmation":
                self.event("proposed")
                self.proposal = (ctx.current_turn(), result["summary"])
            elif name not in WRITE_TOOLS and "error" not in result:
                self.event("tool", page_only={"name": name}, ms=round((time.perf_counter() - t0) * 1000))
        return fiction.data_to_fiction(result)

    def _turn_ctx(self, turn: int, text: str) -> ToolContext:
        """Tool context bound to ONE caller turn. A reply that is still running after the
        caller spoke again (slow cancel after an interrupt) keeps its own turn number and
        words, so it can never treat the newer words as consent."""
        return dataclasses.replace(self.tool_ctx, current_turn=lambda: turn, current_text=lambda: text)

    # ---------------- timeline ----------------

    def event(self, kind: str, *, page_only: dict | None = None, **detail) -> None:
        """One timeline entry: milliseconds since the call connected, a label and small numbers.
        Never the caller's words, the model's words or keypad digits. `page_only` (which lookups ran, so
        roughly what was asked) is for the visitor's own page and is not kept."""
        if len(self.events) < MAX_EVENTS:
            self.events.append({"t_ms": round((time.monotonic() - self.started) * 1000), "kind": kind,
                                "detail": detail})
        if (note := behind.words(kind, {**detail, **(page_only or {})})) is not None:
            live.tech(self.call_sid, note)                     # only on the visitor's own page
        if (note := behind.short(kind, detail)) is not None:
            live.check(self.call_sid, note)
        self.receipt.note(kind, {**detail, **(page_only or {})})
        live.receipt(self.call_sid, self.receipt.counts())

    # ---------------- writer ----------------

    async def writer(self) -> None:
        """The only coroutine that sends on the socket. Drops tokens from stale generations. If the socket
        breaks, what it was sending stays in `unsent` for the writer of the next socket."""
        while True:
            if self.unsent is None:
                self.unsent = await self.out.get()
            gen, payload = self.unsent
            if payload is None:
                return
            if gen is None or gen == self.generation:
                try:
                    await self.ws.send_json(payload)
                except (TypeError, ValueError) as e:           # this one message can't be sent: the line is fine
                    log.warning("message dropped call=%s err=%s", self.call_sid, brief(e))
                except Exception as e:  # noqa: BLE001 - the receiving side learns why, and decides
                    log.info("send failed call=%s err=%s", self.call_sid, type(e).__name__)
                    return
            self.unsent = None

    def _emit(self, gen: int | None, token: str, last: bool) -> None:
        live.agent(self.call_sid, gen, self._without_private(token, "(hidden)"))         # no-op unless this is an owner call (app/live.py)
        if last:
            live.close_line(self.call_sid)
        self.out.put_nowait((gen, {"type": "text", "token": token, "last": last}))

    def _chime(self, always: bool = False) -> None:
        """Before "Done": the ear knows it was saved. Dropped, like words, if the caller speaks first."""
        s = get_settings()
        if s.sounds:
            self.event("chime")
            self._play("saved.wav", always)

    def _play(self, name: str, always: bool = False, interruptible: bool = False) -> None:
        s = get_settings()
        if s.sounds:
            self.out.put_nowait((None if always else self.generation,
                                 {"type": "play", "source": f"{s.public_base_url}/sounds/{name}", "interruptible": interruptible}))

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
        if not task or task.done() or task is asyncio.current_task():      # a reply that failed doesn't wait for itself
            return False
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError, Exception):
            await asyncio.wait_for(task, CANCEL_WAIT_S)
        return True

    async def on_prompt(self, text: str, by_key: bool = False) -> None:
        text = (text or "").strip()
        if self.ending or not text:
            return
        self._heard_caller()
        if self.held is not None:
            # "Hello?", or a voicemail greeting. Only a clear "stop" or "goodbye" means something now.
            if not (self._wants_no_calls(text) and self._can_opt_out()) and not confirm.classify_hang_up(text):
                return
            self.held = None
            await self._best_effort(db.end_screening(self.call_sid))
        if self.practice is not None:
            live.caller(self.call_sid, practice.NOT_SHOWN)
            await self._practice_answer(practice.judge(text))
            return
        if self.code_entry and (m := _SPOKEN_CODE.fullmatch(text)):
            await self._check_code(re.sub(r"\D", "", m[1]))     # never kept, logged or shown to the model
            return
        if self.code_entry and self.judge and confirm.classify_no_text(text):
            await self._judge_here("judge_here")
            return
        if self.judge_entry and (m := _SPOKEN_CODE.fullmatch(text)):
            await self._check_judge(re.sub(r"\D", "", m[1]))
            return
        if self.code_entry and confirm.classify_no_text(text):
            await self._interrupt_with(line("code_not_there"))
            return
        if self.on_hold and not await self._was_for_us(text):
            return
        if await self._same_answer_again(text):
            return
        live.caller(self.call_sid, self._without_private(text, "(hidden)"))
        tip, self.tip = self.tip, ""
        if tip and confirm.classify(text) == "yes":            # "Next, try: ...": then do that
            text = tip
        text = fiction.from_fiction(text)
        self._note_step(text)
        menu, self.menu = self.menu, {}
        if menu and (confirm.classify_hold(text) or confirm.classify_repeat(text) or confirm.classify_speed(text)):
            self.menu, by_key = menu, True                     # the same menu is read out again, so its keys still count
        if not by_key:
            self.uses_keys, self.keyed = False, None
        self.repeats = self.repeats + 1 if confirm.classify_repeat(text) else 0
        if confirm.classify_practice(text):
            await self._practice()
            return
        if confirm.classify_mistake(text):
            await self._mistake()
            return
        if confirm.classify_receipt(text):
            lead = await self._close_question()                # else a yes to nothing in particular would still save it
            done, about = self.receipt.counts(), confirm.about_recording(text)
            await self._interrupt_with(lead + kept_spoken(done, about == "record") if about else (lead if done.get("saved") else "") + receipt_spoken(done))
            return
        if confirm.classify_judge(text) and (self.judge_entry or self._can_start_tour()):
            await self._start_tour()
            return
        if confirm.classify_show_me(text) and self._can_show():
            await self._show_me()
            return
        if self.judge_offer:
            self.judge_offer = False
            answer = confirm.classify(text)
            if answer is not None:
                if answer == "no":
                    await self._interrupt_with(line("judge_tips"))
                    return
                said = await self._send_code()
                if self.code_entry:
                    await self._interrupt_with(said + line("code_sent_judge"))
                else:
                    await self._judge_here("judge_here_no_text")
                return
        if self._wants_no_calls(text) and self._can_opt_out():
            await self._opt_out()
            return
        if confirm.classify_repeat(text) and self.last_reply:
            await self._repeat(line("too_fast") if self.repeats == 2 and self.can_slow and not self.slow else "")
            return
        if confirm.classify_hold(text):
            await self._hold()
            return
        if confirm.classify_menu(text):
            await self._open_menu("main")
            return
        if self.alerts and (minutes := confirm.classify_call_later(text)) is not None:
            await self._call_later(minutes)
            return
        if self.alerts and confirm.classify_bad_time(text):
            lead = await self._close_question()
            await self._interrupt_with(lead + line("call_later_offer"))
            self.tip = "Call me back in 10 minutes"            # a yes does it
            return
        if confirm.classify_called_me(text):
            await self._called_me()
            return
        if (more := confirm.classify_help(text)) is not None:
            await self._guide(more == "more")
            return
        if (wish := confirm.classify_safe_words(text)) is not None and self.user_id is not None:
            await self._safe_words(wish)
            return
        if (speed := confirm.classify_speed(text)) is not None and (speed == "slow" or self.slow or not self.plain):
            if speed == "normal" and self.plain:
                self.plain = False
            await self._speed(slow=speed == "slow")
            return
        if not self.turns and confirm.classify_lost(text):     # "I don't understand", and nothing has been explained yet
            await self._guide(False)
            return
        if (switch := confirm.classify_plain_words(text)) is not None:
            self.plain = switch == "on"
            if switch == "off" and self.slow:
                await self._speed(slow=False)
                return
            self.event("plain_words", on=self.plain)
            if switch == "off" or not (self.turns and confirm.about_the_last_answer(text)):
                await self._interrupt_with(line("plain_on" if self.plain else "plain_off"))
                return                                         # else the model explains the last answer again
        prev_gen = self.generation
        self.generation += 1                      # invalidate first
        was_running = await self._stop_current()
        if was_running and self.streamed.get(prev_gen):
            # Caller started a new turn while we were still talking without an interrupt event.
            self._add("assistant", self.streamed[prev_gen] + " (cut off)")
        if confirm.classify_goodbye(text) or confirm.nothing_more(text, self.last_reply) and not await self._something_waits():
            # A clear farewell: close politely without the model. An open proposal is simply never
            # answered, so nothing is saved by saying goodbye.
            self.event("goodbye")
            await self.end("caller_goodbye")
            return
        self.turns += 1
        self.turn_drafts = 0
        if self.turns > self.max_turns:
            await self.end("turn_limit")
            return
        self._add("user", text)
        self.last_user_text = CallerWords(text)
        self.facts.caller(text)
        self.event("caller_spoke", words=len(text.split()), turn=self.turns)
        gen = self.generation
        self.answered = (answer, time.monotonic(), self.turns, gen) if (answer := confirm.classify(text)) else None
        self.task = asyncio.create_task(self._reply(gen, text, self.turns))

    async def _something_waits(self) -> bool:
        return self.user_id is not None and await db.pending_operation(self.user_id, self.call_sid) is not None

    async def _same_answer_again(self, text: str) -> bool:
        """1 pressed twice, or "Yes. Yes." The second one is not an answer to anything new, so it must not end the reply to
        the first. If it did cut that reply off, "Done, saved" is said again."""
        answer = confirm.classify(text)
        if answer is None or self.answered is None:
            return False
        last, at, turn, gen = self.answered
        if last != answer or turn != self.turns or time.monotonic() - at >= DOUBLE_ANSWER_S:
            return False
        if self.task is not None and not self.task.done():
            return True                                        # the first one is being answered right now
        if self.closed_turn != turn:
            return False
        if gen != self.generation and self.last_reply:
            await self._repeat()
        return True

    async def on_dtmf(self, digit: str | None) -> None:
        """Keypad answer: 1 = yes, 2 = no. Handled as the caller's turn with that word, so
        every rule for a spoken answer applies unchanged (very next turn only, read-back not
        cut off, nothing waiting = nothing saved). Other keys are ignored and do not use up
        the turn, so a slip of the finger doesn't make an open question go stale."""
        self._heard_caller()
        if self.practice is not None and not self.ending:
            self.keys_off_until = time.monotonic() + practice.KEYS_OFF_S
            await self._practice_answer("gave")
            return
        if time.monotonic() < self.keys_off_until:             # the rest of a made-up code
            self.keys_off_until = time.monotonic() + practice.KEYS_OFF_S
            return
        self.pressed, waiting = True, self.on_hold
        if waiting:
            self._end_hold()
        if self._pin_open():
            await self._pin_key((digit or "").strip())
            return
        if self.mode == "guest_alert" and (digit or "").strip() == "9" and not self.ending:
            if self.held is not None:
                self.held = None
                await self._best_effort(db.end_screening(self.call_sid))
            await self._opt_out()
            return
        if self.held is not None and not self.ending:
            await self._say_held(sure=True)                    # voicemail doesn't press keys
            return
        if self.judge_entry and not self.ending and not await self._question_open(digit):
            await self._judge_key((digit or "").strip())
            return
        if self.code_entry and not self.ending and not await self._question_open(digit):
            await self._code_key((digit or "").strip())
            return
        if (digit or "").strip() == "*" and self._can_start_tour() and not self.ending:
            await self._start_tour()                           # for when "judge demo" isn't understood
            return
        if not self.ending and await self._menu_key((digit or "").strip()):
            return
        word = DTMF_WORDS.get((digit or "").strip())
        if self.ending:
            return
        if word is None:
            if waiting:                                        # any key says that they are back
                await self._welcome_back()
            return
        log_event(log, "dtmf", call=self.call_sid, answer=word.lower())
        self.event("keypad", answer=word.lower())
        await self.on_prompt(word, by_key=True)

    # ---------------- the keypad menu ----------------

    async def _menu_key(self, key: str) -> bool:
        """0 opens the menu; in a menu every key does what was just read out. True if the key was used."""
        if key == "0":
            self.event("keypad", answer="menu")
            lead = ""
            if self.user_id is not None and await db.pending_operation(self.user_id, self.call_sid) is not None:
                await db.cancel_open_operations(self.call_sid)         # else 1 could mean yes or the market
                lead = line("keys_unsaved")
            await self._open_menu("main", lead=lead)
            return True
        chosen = self.menu.get(key)
        if chosen is None:
            if not (self.menu and self.uses_keys and len(key) == 1 and key.isdigit()):
                return False
            await self._say_menu(self.menu, line("keys_unknown") + self.menu_text)
            return True
        self.event("keypad", answer="menu")
        if isinstance(chosen, str):
            await self.on_prompt(chosen, by_key=True)
        elif chosen[0] == "show":
            self.menu = {}
            await self._show_me()
        elif chosen[0] in ("alert", "alerts"):
            self.keyed = chosen                                # answered in _from_keys, as this turn
            await self.on_prompt(chosen[1], by_key=True)
        else:
            await self._open_menu(*chosen)
        return True

    async def _open_menu(self, name: str, symbol: str = "", lead: str = "") -> None:
        self.uses_keys = True
        if name == "size":
            items = {k: ("alert", clean(f"Alert me if {NAMES[symbol]} {'drops' if d == 'down' else 'rises'} {n} percent."), symbol, d, n)
                     for k, (d, n) in KEY_SIZES.items()}
            text = line("keys_size").format(stock=NAMES[symbol])
        elif name == "main":
            items = {"1": "How is the market today?", "2": ("stock",), "3": ("alert_stock",), "4": ("alerts", "What alerts do I have?")}
            if self._can_show():
                items |= {"5": ("show",), "6": "Call my phone."}
            text = line("keys_main" if self._can_show() else "keys_main_short")
        else:
            items = {str(i): clean(f"How is {NAMES[s]} doing?") if name == "stock" else ("size", s)
                     for i, s in enumerate(KEY_STOCKS, 1)}
            keys = [f"{i} for {NAMES[s]}" for i, s in enumerate(KEY_STOCKS, 1)]
            text = f"{line('keys_stock' if name == 'stock' else 'keys_alert')}Press {', '.join(keys)}."
        self.menu_text = text.removeprefix(line("keys_stock")).removeprefix(line("keys_alert"))
        await self._say_menu(items, lead + text)

    async def _say_menu(self, items: dict, text: str) -> None:
        await self._interrupt_with(text, remember="(read out a keypad menu)")
        self.menu = items

    def _keys_hint(self, reply: str) -> str:
        """For someone who uses only keys: what to press next. Not part of the answer."""
        if not self.uses_keys or reply.endswith("to cancel."):
            return ""
        return " Press 1 for yes, or 0 for the menu." if _YES_NO.search(reply.rstrip()) else " Press 0 for the menu."

    async def _from_keys(self, gen: int, text: str, turn: int) -> str | None:
        """What a key in the menu asked for, answered without the model."""
        chosen, self.keyed = self.keyed, None
        if chosen is None or self.tool_ctx is None:
            return None
        if chosen[0] == "alerts":
            return await self._alerts_in_words()
        _, _, symbol, direction, pct = chosen
        self.recent_symbols = [symbol]
        self.discussed.append(symbol)
        await self._save_symbols()
        result = await self._guarded_tool(self._turn_ctx(turn, text), gen, "propose_alert",
                                          {"symbol": symbol, "direction": direction, "threshold_pct": pct})
        if result.get("error") == "alert_limit_reached":
            return line("alert_limit_reached")
        if result.get("status") != "awaiting_caller_confirmation":
            return line("change_failed")
        return line("keys_save").format(condition=alert_condition({"symbol": symbol, "direction": direction, "threshold_pct": pct}))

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
        # Calls whose number the phone network vouches for are counted apart, so someone faking the
        # owner's number can't lock the owner out.
        key = "pin:fail:vouched" if self.attested else "pin:fail"
        if not await db.rate_allow(key, PIN_MAX_FAILURES_PER_DAY, DAY):
            self.pin_failures = PIN_MAX_FAILURES_PER_CALL
            log_event(log, "pin_locked", call=self.call_sid)
            self.event("pin", result="locked")
            await self._say(line("pin_locked"))
            return
        if hmac.compare_digest(typed.encode(), s.owner_pin.encode()):
            await db.rate_refund(key)
            uid = await db.owner_user(s.owner_phone)           # first: half an owner is worse than none
            self.verified_owner = True
            self._become_owner(uid)
            live.start(self.call_sid, self.mode, "")
            log_event(log, "pin_ok", call=self.call_sid)
            self.event("pin", result="ok")
            text = await self._best_effort(self._with_missed(uid), line("pin_ok"))
            if await self._best_effort(self.apply_prefs(uid)):
                text = text.replace("PIN accepted.", "PIN accepted. Welcome back.", 1)
            await self._say(text)
            return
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

    # ---------------- a guest's own phone ----------------

    async def _phone_blocker(self) -> dict | None:
        """Why this caller can't verify a phone, or None if they can."""
        if self.stopped:
            return OPTED_OUT                      # they said so on this very call
        return await phone_blocker(self.caller, self.twilio)

    async def _call_note(self) -> str:
        """What a caller whose alerts don't ring should know, true for this caller."""
        try:
            err = await self._phone_blocker()
        except Exception as e:  # noqa: BLE001 - what was just saved is saved, whatever this says
            log.warning("no note call=%s err=%s", self.call_sid, brief(e))
            return confirm.OWNER_ONLY_NOTE
        if err is None:
            return line("how_to_be_called")
        return {"no_number": line("no_number"), "opted_out": line("opted_out_note"),
                "country_not_allowed": line("country_note")}.get(err["error"], confirm.OWNER_ONLY_NOTE)

    def _wants_no_calls(self, text: str) -> bool:
        return confirm.classify_opt_out(text) or self.mode == "guest_alert" and confirm.classify_wrong_number(text)

    def _can_opt_out(self) -> bool:
        return (not (self.tool_ctx and self.tool_ctx.is_owner) and self.caller.identifies_one_caller
                and bool(get_settings().twilio_verify_service_sid))

    async def _opt_out(self) -> None:
        # First what needs nobody else: whatever fails next, this call is over for calling them.
        self.code_entry, self.judge_entry, self.stopped = False, False, True
        if self.tool_ctx is not None:
            self.tool_ctx.can_call = False
        written = True
        if self.caller:
            # Stopping is always safe, so anyone may. Remembering it for 30 days would let a faked
            # caller ID shut the real person out, so that takes a call we placed, a code typed on
            # this call, or a caller ID the network vouches for.
            proven = self.mode == "guest_alert" or self.verified_guest or self.attested
            written = await optouts.stop(self.caller, remember=proven)
        log_event(log, "opted_out", call=self.call_sid, written=written)
        self.event("opted_out")
        await self._interrupt_with(line("opted_out" if written else "opted_out_unsaved"))

    async def _call_later(self, minutes: int) -> None:
        """"Call me back in 10 minutes", on a call we placed. The caller's own clear words are the request,
        so there is no second question; what can't be kept is not promised."""
        s, guest, due = get_settings(), self.mode == "guest_alert", time.time() + minutes * 60
        refuse = None
        if not CALL_LATER_MIN[0] <= minutes <= CALL_LATER_MIN[1]:
            refuse = "call_later_range"
        elif guest and not (self.caller and self.tool_ctx.can_call):
            refuse = "call_later_limit"                        # opted out or expired meanwhile
        elif guest and not await db.is_judge(self.user_id):
            if quiet_for_phone(self.caller.e164, due):
                refuse = "call_later_night"
            elif await db.rate_count(self.caller.rate_key("guest:out"), DAY) >= s.guest_calls_per_day:
                refuse = "call_later_limit"
        self.event("call_later", minutes=minutes, ok=refuse is None)
        if refuse is not None:
            await self._interrupt_with(line(refuse))
            return
        await db.schedule_callback(self.user_id, self.alerts, due, guest)
        log_event(log, "call_back_requested", call=self.call_sid, minutes=minutes, guest=guest)
        when = f"{minutes} minutes" if minutes % 60 else "an hour" if minutes == 60 else f"{minutes // 60} hours"
        self.generation += 1
        await self._stop_current()
        self._chime(always=True)
        await self.end("call_later", line("call_later").format(when=when))

    async def _my_safe_words(self, replace: bool = False) -> str:
        words = await db.safe_words(self.user_id, safewords.new(), replace)
        self.private_words.append(words)
        return words

    def _without_private(self, text: str, instead: str = "(safe words)") -> str:
        """For the model and for screens: whatever was said, cut off or repeated, they never get the safe words."""
        for w in self.private_words:
            text = re.sub(r"[\W_]+".join(re.escape(x) for x in w.split()), instead, text, flags=re.I)      # also "Lucky, kettle."
        return text

    async def _safe_words(self, wish: str) -> None:
        """"How do I know it's you?" The words are said only where nobody can fish for them: on a call we
        placed, or on the call where this phone's code (or the owner's PIN) was just typed."""
        trusted, lead = self._trusted, await self._close_question()
        self.event("safe_words", said=trusted)
        if not trusted:
            await self._interrupt_with(lead + line("safe_words_not_here"))
            return
        words = await self._my_safe_words(replace=wish == "change")
        await self._interrupt_with(lead + line("safe_words_new" if wish == "change" else "safe_words_proof").format(words=words),
                                   remember=SAFE_WORDS_SAID)

    async def _close_question(self) -> str:
        """Before an answer to something else: a yes after it must not mean the change that was waiting."""
        if self.user_id is None:
            return ""
        try:
            if await db.pending_operation(self.user_id, self.call_sid) is None:
                return ""
            await db.cancel_open_operations(self.call_sid)
        except Exception as e:  # noqa: BLE001 - then the next turn cancels it, or reads it out again (_answer_pending)
            log.warning("question not closed call=%s err=%s", self.call_sid, brief(e))
            self.interrupted_turns.add(self.turns)
            return ""
        return line("keys_unsaved")

    async def _called_me(self) -> None:
        """"Did you just call me?" The truth goes only to a number that can't be faked. Everybody else gets the same words
        whether we called or not, or a stranger could find out who gets our calls."""
        lead = await self._close_question()
        if self.mode in (*OPENINGS, "outbound_test"):
            await self._interrupt_with(lead + line("called_this"))
            return
        told = self.caller.identifies_one_caller and (self.attested or self.verified_owner or self.verified_guest)
        self.event("called_me", told=told)
        if not told:
            await self._interrupt_with(lead + line("called_unknown"))
            return
        at = await db.last_placed(self.caller.rate_key("placed"), DAY)
        await self._interrupt_with(lead + (line("called_no") if at is None else line("called_yes").format(when=_how_long_ago(time.time() - at))))

    def _note_step(self, text: str) -> None:
        step = guide.step_of(text)
        self.new_step = step is not None and step not in self.tried
        if step is not None:
            self.tried.add(step)

    async def _steps(self) -> list[str]:
        """What makes sense to suggest on this call."""
        if self.mode in ("alert", "guest_alert") and self.alerts:
            return list(guide.ON_AN_ALERT)
        if self.tool_ctx is not None and self.tool_ctx.is_owner:
            return [s for s in guide.OWNER if s != "practice" or self.mode not in (*OPENINGS, "outbound_test")]
        no = set() if self._can_show() and not self.verified_guest else {"show"}
        if self.verified_guest or await self._best_effort(self._phone_blocker(), OPTED_OUT) is not None:
            no.add("phone")
        return [s for s in guide.VISITOR if s not in no]

    async def _guide(self, more: bool) -> None:
        """"What can you do?" Three things to say, in words that work."""
        lead, stock = await self._close_question(), self._topic()
        keys = guide.choose(await self._steps(), self.tried, self.offered)
        self.offered |= set(keys)
        self.event("guide", more=more)
        intro = "" if more or self.guided else line("guide_intro")
        self.guided = True
        await self._interrupt_with(lead + intro + guide.suggestions(keys, stock))

    def _topic(self) -> str | None:
        return next((s for s in self.recent_symbols if s in STOCKS), None)

    async def _next_try(self, reply: str, turn: int) -> str:
        """After they tried a suggestion: one more, if the answer leaves room for it. Not part of the answer."""
        if (not (self.guided and self.new_step) or self.tips >= guide.TIPS_PER_CALL or self.uses_keys or self.code_entry or self.menu
                or not reply.rstrip().endswith((".", "!")) or (self.proposal is not None and self.proposal[0] == turn)):
            return ""
        (key,) = guide.choose(await self._steps(), self.tried, set(), 1)
        if key in self.tried:
            return ""
        self.new_step, self.tips, self.tip = False, self.tips + 1, guide.phrase(key, self._topic())
        self.offered.add(key)
        return f" Next, try: {self.tip}"

    async def _interrupt_with(self, text: str, remember: str | None = None, staged: bool = False) -> None:
        """A fixed line that replaces whatever is being said."""
        self.generation += 1
        await self._stop_current()
        await self._say(text, remember, staged=staged)

    # ---------------- practice a scam call ----------------

    async def _practice(self) -> None:
        """We play a scam caller, with fixed words. Until it ends, on_prompt, on_partial and on_dtmf send everything here."""
        if self.mode in (*OPENINGS, "outbound_test"):
            await self._interrupt_with(line("practice_not_here"))
            return
        lead, self.judge_offer = await self._close_question(), False
        script = practice.SCRIPTS[self.practices % len(practice.SCRIPTS)]
        intro = line("practice_intro" if not self.practices else "practice_intro_again")
        self.asked_again = 0
        self.practices, self.practice = self.practices + 1, [script, False, False]
        self.event("practice")
        note = "(You and the caller practiced spotting a scam call. It is over.)"
        await self._interrupt_with(lead + intro, note, staged=True)
        self._play_scammer(script.opening, after=lead + intro)

    def _play_scammer(self, words: str, after: str = "") -> None:
        if after:
            self._play("ring.wav", interruptible=True)
        self.staged.add(self.generation)
        self._emit(self.generation, words, True)
        self._spoke(words)
        self.quiet_since += speech_seconds(after)              # the silence begins after both

    async def _practice_answer(self, how: str) -> None:
        """How they did, without a word of what they said, and without keeping it."""
        script, pushed, unheard = self.practice
        if how == "again" and self.asked_again < 2:            # "What?" is no answer yet
            self.asked_again += 1
            self.generation += 1
            await self._stop_current()
            self._play_scammer(script.push if pushed else script.opening)
            return
        how = "unclear" if how == "again" else how
        if unheard and how != "stop" or how == "unclear" and not pushed:
            self.practice[1:] = [pushed or not unheard, False]
            self.generation += 1
            await self._stop_current()
            self._play_scammer(script.opening if unheard else script.push)
            return
        self.practice = None
        self.silence_asked = False
        if how == "stop":
            await self._interrupt_with(line("practice_stopped"), "(The practice is over.)")
            return
        first = {"spotted": "practice_spotted", "safe words": "practice_safe_words", "gave": "practice_gave"}.get(how, "practice_unclear")
        a, b, third = script.signs
        signs = f"{script.pushed if pushed else a}, {b}, and {third}"
        await self._interrupt_with(f"{line(first)} {line('practice_lesson').format(signs=signs)}", "(The practice is over.)", staged=True)

    # ---------------- "make a mistake" ----------------

    async def _mistake(self) -> None:
        """A wrong sentence, on purpose, through the same checks as the model's words. What comes out is what is said."""
        lead = await self._close_question()
        self.facts.proposal = None
        kind, stock = MISTAKES[self.mistakes % len(MISTAKES)], self._topic() or "NVDA"
        self.mistakes += 1
        if self.tool_ctx is not None:
            self.tool_ctx.scenario = await self._best_effort(db.active_overrides(self.tool_ctx.user_id), self.tool_ctx.scenario)
        name, wrong = NAMES[stock], ""
        if kind == "mistake_number":
            moved = MockMarket().quote(stock, self.facts.scenario()).change_pct
            wrong = f"{name} is {'down' if moved > 0 else 'up'} 40 percent today."
        elif kind == "mistake_advice":
            wrong = f"You should buy {name} now."
        else:
            wrong = "Credit card number, please."
        promises, guard = PromiseGuard(), NumberGuard(self.facts, self.turns, [stock])
        right = guard.feed(promises.feed(clean(wrong + " "))) + guard.feed(promises.flush()) + guard.flush()
        if promises.stopped:
            right = right + guard.joint() + line(promises.broke)
            self.event("promise", kept=promises.broke, turn=self.turns)
        if guard.checked:
            self.event("numbers", checked=guard.checked, fixed=guard.fixed, turn=self.turns)
        if not (promises.stopped or guard.stopped):
            await self._interrupt_with(lead + line("mistake_missed"))
            return
        await self._interrupt_with(lead + line(kind).format(lie=wrong, right=right), f"(You showed the caller how a wrong sentence is stopped.) {right}", staged=True)
        self.last_reply = clean(right)                         # "say that again": only the right one

    async def _send_code(self) -> str:
        """The caller said yes. Checks again (the proposal may be minutes old), then texts the code."""
        s = get_settings()
        if await self._phone_blocker() is not None:
            return line("code_not_sent")
        minute = self.caller.rate_key("verify:minute")
        if not await db.rate_allow(minute, 1, 60):      # nobody's phone can be flooded with texts
            return line("code_wait")
        # Judges have their own budget: other callers can't use up the texts the tour needs.
        key, per_phone, everyone, total = (
            ("verify:judge", 6, "verify:judges", s.judge_codes_per_day) if self.judge
            else ("verify", CODES_PER_NUMBER_PER_DAY, "verify:global", s.verify_codes_per_day))
        if not (await db.rate_allow(self.caller.rate_key(key), per_phone, DAY)
                and await db.rate_allow(everyone, total, DAY)):
            return line("code_limit")
        service = self.twilio.verify.v2.services(s.twilio_verify_service_sid)
        try:
            await asyncio.wait_for(asyncio.to_thread(service.verifications.create, to=self.caller.e164, channel="sms"),
                                   VERIFY_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001 - Twilio's message can hold the number: log only the type
            log.warning("verify send failed call=%s err=%s", self.call_sid, type(e).__name__)
            self.event("code", result="not_sent")
            await db.rate_refund(minute)
            return line("code_not_sent")
        self.code_entry, self.code_digits, self.code_failures = True, "", 0
        self.silence_s = max(self.silence_s, 45) if self.silence_s else 0     # a text takes a while
        self.event("code", result="sent")
        return line("code_sent").format(per_day=s.guest_calls_per_day, days=s.guest_alert_days)

    async def _question_open(self, digit: str | None) -> bool:
        return ((digit or "").strip() in DTMF_WORDS and not self.code_digits and not self.judge_digits and self.tool_ctx is not None
                and await db.pending_operation(self.tool_ctx.user_id, self.call_sid) is not None)

    async def _code_key(self, key: str) -> None:
        if key == "#" and self.judge:
            await self._judge_here("judge_here")
        elif key == "*":
            self.code_digits = ""
        elif len(key) == 1 and key.isdigit():
            self.code_digits += key
            if len(self.code_digits) == CODE_DIGITS:
                code, self.code_digits = self.code_digits, ""
                await self._check_code(code)

    async def _check_code(self, code: str) -> None:
        s = get_settings()
        service = self.twilio.verify.v2.services(s.twilio_verify_service_sid)
        try:
            check = await asyncio.wait_for(
                asyncio.to_thread(service.verification_checks.create, to=self.caller.e164, code=code), VERIFY_TIMEOUT_S)
            ok = check.status == "approved"
        except Exception as e:  # noqa: BLE001 - expired codes come back as errors
            log.warning("verify check failed call=%s err=%s", self.call_sid, type(e).__name__)
            ok = False
        if not ok:
            self.code_failures += 1
            self.event("code", result="wrong")
            self.code_entry = self.code_failures < CODE_TRIES
            await self._interrupt_with(line("code_wrong" if self.code_entry else "code_closed"))
            return
        now = time.time()
        # A code works once, so a hiccup here would cost them a second text.
        n = await db.patiently(lambda: db.verify_phone(self.user_id, self.caller.e164, self.caller.rate_key("opt"), now,
                                                       now + s.guest_alert_days * DAY))
        self.code_entry, self.verified_guest, self.silence_s = False, True, float(s.silence_seconds)
        self.tool_ctx.can_call = True
        self.system += "\nThe caller verified this phone: alerts they save now will call it."
        log_event(log, "guest_verified", call=self.call_sid)
        self.event("code", result="ok")
        self.generation += 1
        await self._stop_current()
        self._chime(always=True)
        if self.slow:
            await self._best_effort(db.save_slow(self.user_id, True))
        words = await self._best_effort(self._my_safe_words())
        learn = line("safe_words_learn").format(words=words) if words else ""
        if self.judge:
            await db.arm_judge_demo(self.user_id, *JUDGE_DEMO, now + JUDGE_DEMO_S)
            await self._interrupt_with(f"{learn} {line('judge_ready')}",
                                       remember=f"{SAFE_WORDS_SAID} {line('judge_ready')}")
            return
        done = line("code_ok").format(days=s.guest_alert_days, per_day=s.guest_calls_per_day,
                                      alerts="1 alert" if n == 1 else f"{n} alerts")
        await self._interrupt_with(f"{done} {learn}", remember=f"{done} {SAFE_WORDS_SAID}")

    # ---------------- the judges' tour ----------------

    def _can_start_tour(self) -> bool:
        return (bool(get_settings().judge_code) and not self.judge and not self.judge_entry
                and self.mode in ("inbound", "owner_inbound"))

    async def _start_tour(self) -> None:
        self.judge_entry, self.judge_digits = True, ""
        await self._interrupt_with(await self._close_question() + line("judge_ask"))

    def _can_show(self) -> bool:
        return (self.mode in ("inbound", "owner_inbound", "judge_inbound") and self.user_id is not None
                and not (self.tool_ctx and self.tool_ctx.is_owner))

    async def _show_me(self) -> None:
        """"Show me": the alert itself, played on the call they are on, for anyone. No phone rings and nothing is
        saved; only this caller's demo market moves, so every follow-up question has the same numbers."""
        self.event("show_me", ok=not self.verified_guest)
        if self.verified_guest:                                # their alerts really ring: a made-up drop must not do that
            await self._interrupt_with(line("judge_ready" if self.judge else "show_me_real"))
            return
        self.judge_offer = False
        await db.cancel_open_operations(self.call_sid)         # "Yes" now means the details, nothing older
        alert = _INTRO.sub("", await self._demo_alert())
        self.system += "\nAfter you have answered, tell the caller once: to get a real alert call, say \"call my phone\"."
        self.generation += 1
        await self._stop_current()
        self._emit(self.generation, line("show_me"), True)
        self._play("ring.wav", interruptible=True)
        await self._say(f"{OPENINGS['alert']} {line('show_me_words')} {alert}", hint=True)
        self.last_reply = clean(alert)                         # "say that again", "I'm back": without the introduction

    async def _demo_alert(self) -> str:
        """The demo stock drops, for this caller only, and the model knows what was just said about it."""
        symbol, change, threshold = JUDGE_DEMO
        await db.show_judge_market(self.user_id, symbol, change, time.time() + JUDGE_DEMO_S)
        self.recent_symbols = [symbol]
        self.system += (f"\nThe caller just heard a demo alert on this call: {symbol} is {change:+.1f}% today "
                        "(simulated). If asked why it moved, use get_market_context and get_news, and never invent "
                        "a cause the tools don't state.")
        spy = MockMarket().quote("SPY", await db.active_overrides(self.user_id)).change_pct
        return alert_greeting({"alerts": [{"symbol": symbol, "change_pct": change, "threshold_pct": threshold, "market_pct": spy}]})

    async def _judge_here(self, why: str) -> None:
        """No call back is possible (a browser, a phone that can't be texted, a text that never
        came), so the judge hears the same alert on this call. Nothing is saved, nobody is called."""
        self.code_entry, self.judge_offer, self.silence_s = False, False, float(get_settings().silence_seconds)
        await db.cancel_open_operations(self.call_sid)         # "Yes" now means the details, nothing older
        log_event(log, "judge_alert_here", call=self.call_sid, why=why)
        alert = await self._demo_alert()
        await self._interrupt_with(f"{line(why)} {_INTRO.sub('', alert)}")

    async def _judge_key(self, key: str) -> None:
        if key == "*":
            self.judge_digits = ""
        elif len(key) == 1 and key.isdigit():
            self.judge_digits += key
            if len(self.judge_digits) == CODE_DIGITS:
                typed, self.judge_digits = self.judge_digits, ""
                await self._check_judge(typed)

    async def _check_judge(self, typed: str) -> None:
        """The code opens the tour, nothing else: no owner tools, and no call to a phone that
        wasn't verified. See app/judges.py."""
        result = await judges.check_code(self.caller, typed)
        if result != "ok":
            self.judge_failures += 1
            self.judge_entry = result == "wrong" and self.judge_failures < CODE_TRIES
            self.event("judge", result="wrong")
            await self._interrupt_with(line("judge_wrong" if self.judge_entry else "judge_closed"))
            return
        self.judge, self.judge_entry = True, False
        log_event(log, "judge_tour", call=self.call_sid)
        self.event("judge", result="ok")
        self.judge_offer = await self._phone_blocker() is None
        if self.judge_offer:
            await self._interrupt_with(line("judge_ok"))
        else:
            await self._judge_here("judge_here_no_callback")

    def _become_owner(self, user_id: int) -> None:
        self.user_id = user_id
        self.tool_ctx = ToolContext(user_id=user_id, call_sid=self.call_sid, current_turn=lambda: self.turns,
                                    can_call=True, is_owner=True, current_text=lambda: self.last_user_text.text, facts=self.facts)
        self.system += ("\nThe caller typed the owner's PIN: this is the owner. Their alerts are real and "
                        "will place calls to their phone.")

    async def _say(self, text: str, remember: str | None = None, hint: bool = False, staged: bool = False) -> None:
        """A fixed line from the server (not the model). `remember`: what the model is told instead of the
        exact words, for things it has no need to know. `staged`: a part we play, so nothing in it is a fact."""
        gen, spoken = self.generation, clean(text)
        self.troubles = 0
        self._emit(gen, spoken, False)
        self._emit(gen, self._keys_hint(spoken) if hint else "", True)
        self._add("assistant", remember or spoken)
        if staged:
            self.staged.add(gen)
        else:
            self.facts.heard(spoken)
        self._spoke(spoken)

    # ---------------- a person, or voicemail? ----------------

    @property
    def surely_a_person(self) -> bool:
        return self.pressed or self.turns > 0

    async def on_verdict(self, answered_by: str) -> None:
        """Twilio's answer. "unknown" counts as a person, as it always has."""
        if self.ending or self.surely_a_person:                # a conversation has started: leave it
            return
        if answered_by.startswith("machine") or answered_by == "fax":
            self.event("voicemail")
            await self.end("voicemail")
            return
        await self._say_held(sure=answered_by == "human")

    async def _say_held(self, sure: bool = False) -> None:
        """What waited for a person. Only when it surely is one do the safe words come first; otherwise a
        voicemail box could be listening, and they are offered instead."""
        if self.held is None:
            return
        words = None
        if sure and self.user_id is not None:
            try:
                words = await asyncio.wait_for(self._my_safe_words(), SAFE_WORDS_WAIT_S)
            except Exception as e:  # noqa: BLE001 - whatever is wrong there, the news still has to be told
                log.warning("safe words not ready call=%s err=%s", self.call_sid, type(e).__name__)
        text, self.held = self.held, None                      # after the wait: until then nothing else is answered
        if text is None:
            return
        text = (line("safe_words").format(words=words) if words else line("safe_words_offer")) + " " + text
        self.event("person")
        live.agent(self.call_sid, None, self._without_private(text, "(hidden)"))
        live.close_line(self.call_sid)
        # Like a greeting, why we called can't be cut off: people say "Hello?" while it starts. The rest can.
        m = _NEWS.match(text)
        cut = m.end() if m else len(text)
        self.out.put_nowait((None, {"type": "text", "token": text[:cut], "last": cut == len(text), "interruptible": False}))
        if cut < len(text):
            self.out.put_nowait((None, {"type": "text", "token": text[cut:], "last": True}))
        self._spoke(text)
        await self._best_effort(db.end_screening(self.call_sid))      # last: nothing said meanwhile may be answered first

    async def screen_watch(self) -> None:
        await asyncio.sleep(SCREEN_MAX_S)
        if not self.ending:
            await self._say_held()

    # ---------------- silence and "say that again" ----------------

    def _heard_caller(self) -> None:
        self.quiet_since, self.silence_asked = time.monotonic(), False

    def _spoke(self, text: str) -> None:
        """A finished reply: remember it for "say that again", and start the silence timer after
        the time it takes to say (Twilio's speaker events correct this when they arrive)."""
        self.last_reply = text.removeprefix(FILLER)
        self.quiet_since = time.monotonic() + speech_seconds(text)
        self._tune_hearing(text)

    def _tune_hearing(self, last: str) -> None:
        """Tell the speech recognizer what may be said now. Sent after our own words, and only if it changed."""
        if not (self.can_hint and get_settings().dynamic_hints) or self.ending:
            return
        words = hints.for_moment(self.recent_symbols, on_hold=self.on_hold, **hints.asked(last))
        if words != self.hints:
            self.hints, self.hints_sent = words, time.monotonic()
            self.out.put_nowait((None, {"type": "hints", "hints": words}))

    def new_line(self) -> None:
        """A new connection: what the last one was told may be gone, so it is told again after the next reply."""
        self.hints = stt_hints()

    def on_info(self, name: str, value) -> None:
        """Twilio's speaker events."""
        on = str(value).lower() in ("on", "true")
        if name == "agentSpeaking":
            self.speaking_since = time.monotonic() if on else None
            if not on:
                self.quiet_since = time.monotonic()
        elif name == "clientSpeaking":
            self._heard_caller()

    async def silence_watch(self) -> None:
        """Ask once after silence_s of quiet, then end the call politely. A quiet line otherwise
        stays open (and billed) until the time limit."""
        if not self.silence_s:
            return
        while not self.ending:
            await asyncio.sleep(min(0.5, self.silence_s / 5))
            now = time.monotonic()
            if self.held is not None or self.detached or (self.on_hold and now < self.hold_until):
                continue                                       # we are the ones who are waiting
            if self.on_hold:                                   # they never came back: ask, as after any silence
                self.on_hold, self.quiet_since = False, now - self.silence_s
            if self.speaking_since is not None and now - self.speaking_since < SPEAKING_CAP_S:
                continue
            if self.task is not None and not self.task.done():
                continue                                       # a reply is being prepared
            if now - self.quiet_since < self.silence_s:
                continue
            if self.practice is not None:
                await self._practice_answer("unclear")
                continue
            if _FAREWELL.search(self.last_reply or "") and not await self._something_waits():
                await self.end("caller_goodbye")               # the model said goodbye, and nobody has said more
                return
            if self.silence_asked:
                await self.end("silence")
                return
            self.silence_asked = True
            self.event("silence")
            await self._ask_still_there()

    async def _ask_still_there(self) -> None:
        """A yes to "are you still there?" is not a yes to an open proposal, so close that first
        and say so."""
        key = "still_there_keys" if self.uses_keys or not self.turns else "still_there"
        if self.tool_ctx is not None:
            try:
                op = await db.pending_operation(self.tool_ctx.user_id, self.call_sid)
                if op is not None:
                    await db.cancel_operation(op["id"], self.tool_ctx.user_id, self.call_sid)
                    key = "still_there_unsaved"
            except Exception as e:  # noqa: BLE001 - then nothing is asked that a yes could answer
                log.warning("question not closed call=%s err=%s", self.call_sid, brief(e))
                key = "still_here"
        repeatable = self.last_reply
        await self._say(line(key))
        self.last_reply = repeatable                           # "what did you say?" means the real reply

    # ---------------- "hold on" ----------------

    async def _hold(self) -> None:
        """Not a turn, so an open question stays open. Until they are back, the room is not our business."""
        before = self.last_reply if self.last_reply != self.greeted else None
        self.on_hold, self.hold_since = True, time.monotonic()
        self.hold_until = self.hold_since + HOLD_MAX_S
        self.event("hold")
        await self._interrupt_with(line("hold"))
        self.last_reply = before                               # what "I'm back" says again

    async def _was_for_us(self, text: str) -> bool:
        """Something was said while on hold. True: a question for us, so the hold is over and it is answered."""
        if confirm.classify_hold(text):
            self.hold_until = time.monotonic() + HOLD_MAX_S
            return False
        if confirm.classify_back(text) or confirm.classify(text) is not None:
            # A bare yes or no may have been for somebody else, so it only brings the question back.
            await self._welcome_back()
            return False
        if not (plan(fiction.from_fiction(text), []) or confirm.meant_for_us(text)):
            return False                                       # said in the room: not answered, shown or kept
        self._end_hold()
        return True

    def _end_hold(self) -> None:
        self.on_hold = False
        self.event("back", seconds=round(time.monotonic() - self.hold_since))

    async def _welcome_back(self) -> None:
        self._end_hold()
        if self.last_reply:
            await self._repeat(line("back") + " ")
        elif self._can_ask_again():
            await self._ask_again(line("back") + " ")
        else:
            await self._interrupt_with(line("back") + " What would you like to know?")

    def _can_ask_again(self) -> bool:
        """The last question never got its whole answer. Never a yes or a no: those are the caller's to repeat."""
        asked = self.last_user_text.text
        return bool(self.turns and asked) and confirm.classify(asked) is None

    async def _ask_again(self, lead: str) -> None:
        """Answer the same question from the start, after a few words of our own."""
        self._emit(None, lead, False)
        await self.on_prompt(self.last_user_text.text)

    @property
    def _trusted(self) -> bool:
        """On this call we know who it is: we dialed the phone, or its code or the PIN was typed."""
        return self.mode in (*OPENINGS, "outbound_test") or self.verified_guest or self.verified_owner

    async def _speed(self, slow: bool) -> None:
        """"Speak slower" / "normal speed". Twilio changes the voice for the next words we send, so the change
        goes first. If it refuses, on_error says so."""
        if slow and not self.can_slow:
            await self._interrupt_with(line("slower_cannot"))
            return
        if slow == self.slow:
            await self._interrupt_with(line("slower_already") if slow else line("normal_speed"))
            return
        self.slow = slow
        self.event("slower", on=slow)
        if self._trusted and self.user_id is not None:
            await self._best_effort(db.save_slow(self.user_id, slow))
        s = get_settings()
        self.speed_sent = time.monotonic()
        change = {"type": "config", "language": {"ttsProvider": "ElevenLabs", "voice": s.voice_slow if slow else s.voice_normal}}
        if slow and self.last_reply:
            await self._repeat(line("slower") + " ", first=change)
            return
        if slow and self._can_ask_again():                     # said while the answer was still coming
            self.out.put_nowait((None, change))
            await self._ask_again(line("slower") + " ")
            return
        self.generation += 1
        await self._stop_current()
        self.out.put_nowait((None, change))
        await self._say(line("slower") + " What would you like to know?" if slow else line("normal_speed"))

    async def on_error(self, description: str) -> None:
        """Twilio refused something. Only a refused speed matters to the caller: they were told it changed.
        A refused list of hints is never tried again: ten bad messages in a row would end the connection."""
        voice = bool(_VOICE_ONLY.search(description))
        if self.hints_sent and time.monotonic() - self.hints_sent < SPEED_ERROR_S and not voice:
            self.can_hint = False
            self.event("hints_refused")
            if _HINT_ERROR.search(description):
                return
        if not (self.slow and self.speed_sent and time.monotonic() - self.speed_sent < SPEED_ERROR_S
                and _VOICE_ERROR.search(description)) or self.ending:
            return
        self.slow, self.can_slow = False, False                # not tried again on this call
        if self._trusted and self.user_id is not None:
            await self._best_effort(db.save_slow(self.user_id, False))
        self.event("slower", on=False)
        await self._interrupt_with(line("slower_cannot"))

    async def _repeat(self, lead: str = "", first: dict | None = None) -> None:
        """Say the last finished reply again, word for word. Not a turn, so a question that is open
        stays open; and if it was cut off before, the caller now hears it in full. `lead` is said before it,
        `first` is sent before that."""
        self.generation += 1
        await self._stop_current()
        gen, text = self.generation, self.last_reply
        self.event("repeat")
        self.interrupted_turns.discard(self.turns)
        if first is not None:
            self.out.put_nowait((None, first))
        if lead:
            self._emit(gen, lead, False)
        self.streamed[gen] = text
        self._emit(gen, text, False)
        self._emit(gen, "", True)
        if self.history and self.history[-1].role == "assistant":
            self.history[-1].text = text
            self.reply_turn[gen] = len(self.history) - 1
        self._spoke(text)

    def _late_interrupt(self) -> bool:
        """Twilio doesn't promise that the 'interrupt' for the agent's old reply arrives before
        the 'prompt' with the caller's new words. If the current reply hasn't said a word yet,
        the caller can't be talking over it: the interrupt is about the reply before."""
        return (not self.streamed.get(self.generation)
                and len(self.history) >= 2 and self.history[-1].role == "user"
                and self.history[-2].role == "assistant")

    async def on_interrupt(self, heard: str) -> None:
        heard = (heard or "").strip()
        late = self._late_interrupt()
        if self.practice is not None and practice.before_the_scammer(heard, line("practice_intro") + line("practice_intro_again")):
            self.practice[2] = True                            # they talked over the introduction: that was no answer
        if self.generation - late in self.staged:
            heard = ""                                         # a scam script or a made-up number is not for the model
        if late:
            await self._interrupt_previous_reply(heard)
            return
        self._heard_caller()
        live.cut(self.call_sid)
        prev_gen = self.generation
        self.generation += 1                      # writer now drops prev_gen tokens
        self.interrupts += 1
        self.event("interrupt", heard_words=len(heard.split()), turn=self.turns)
        # The caller cut this turn's reply short, so any change it proposed was not heard in
        # full. Its proposals are cancelled when the next turn starts (by then a DB write that
        # was already running in a worker thread has landed, so it is cancelled too).
        # Unless all they missed was "Should I save that? Press 1": then they know what will change.
        was_running = await self._stop_current()
        if was_running or not confirm.heard_enough(self.streamed.get(prev_gen, ""), heard):
            self.interrupted_turns.add(self.turns)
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
        if confirm.heard_enough(self.history[-2].text, heard):
            self.event("late_interrupt", heard_words=len(heard.split()), turn=self.turns - 1)
            return                                             # they knew what they were answering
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
        self.task = asyncio.create_task(self._reply(gen, self.last_user_text.text, self.turns))

    # ---------------- partial prompts ----------------

    @staticmethod
    def _key(name: str, args: dict) -> str:
        return name + json.dumps(args, sort_keys=True)

    async def on_partial(self, text: str) -> None:
        """Words while the caller is still talking. Start the market lookups they make obvious;
        never a turn, never an interrupt, never a write."""
        if (text or "").strip():
            self._heard_caller()
        if self.ending or self.tool_ctx is None or self.on_hold or self.practice is not None:
            return
        calls = [(n, a) for n, a in plan(fiction.from_fiction(text or ""), self.recent_symbols) if n in EARLY_TOOLS]
        live.hearing(self.call_sid)
        self._consider_draft(text or "")
        now = time.monotonic()
        calls = [(n, a) for n, a in calls
                 if not (self._key(n, a) in self.early and now - self.early[self._key(n, a)][0] < PARTIAL_TTL_S)]
        if not calls:
            return
        ctx = dataclasses.replace(self.tool_ctx, scenario=await db.active_overrides(self.tool_ctx.user_id))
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

    # ---------------- an answer started early ----------------

    def _draft_state(self) -> tuple:
        """Everything the answer depends on besides the words. If any of it changed, the guess is worthless."""
        return (self.system, self.plain, self.slow, tuple(self.recent_symbols), tuple((t.role, t.text) for t in self.history))

    def _consider_draft(self, text: str) -> None:
        text = fiction.from_fiction(text.strip())
        words = same_words(text)
        if self.draft is not None and self.draft.words == words:
            return                                             # already on it
        self._drop_draft()
        if (not get_settings().early_answer or self.ending or self.held is not None or self.on_hold or self.detached
                or self.code_entry or self.judge_entry or self.judge_offer       # digits may be spoken: never for the model
                or (self.task is not None and not self.task.done())
                or self.turn_drafts >= DRAFTS_PER_TURN or self.drafts >= DRAFTS_PER_CALL or self.turns >= self.max_turns
                or len(words.split()) < DRAFT_MIN_WORDS or self._server_answers(text)):
            return
        self.draft_timer = asyncio.create_task(self._start_draft(text, words))

    def _server_answers(self, text: str) -> bool:
        """Words that never reach the model, so preparing an answer to them makes no sense."""
        return (confirm.classify(text) is not None or confirm.classify_another(text) is not None or asked_term(text) is not None
                or any(is_it(text) for is_it in (
                    confirm.classify_goodbye, confirm.classify_opt_out, confirm.classify_repeat, confirm.classify_judge,
                    confirm.classify_since_when, confirm.classify_show_me, confirm.classify_hold, confirm.classify_menu, confirm.classify_catch_up,
                    confirm.classify_safe_words, confirm.classify_practice, confirm.classify_mistake, confirm.classify_receipt, confirm.classify_called_me,
                    confirm.classify_help, confirm.classify_speed, confirm.classify_plain_words, confirm.classify_bad_time,
                    confirm.classify_call_later)))

    async def _start_draft(self, text: str, words: str) -> None:
        await asyncio.sleep(DRAFT_SETTLE_S)
        if await db.pending_operation(self.tool_ctx.user_id, self.call_sid) is not None:
            return                                             # a yes, a no or a correction: that needs its turn
        draft = Draft(words, self._draft_state())
        turn = self.turns + 1
        ctx = dataclasses.replace(self._turn_ctx(turn, text), scenario=await db.active_overrides(self.tool_ctx.user_id))
        calls = plan(text, self.recent_symbols)
        system = self._system_now() + await prefetch(ctx, calls, False, {k: t for k, (_, t) in self.early.items()})

        async def tools(name: str, args: dict) -> dict:
            draft.used_tool = True
            if name in WRITE_TOOLS:
                await draft.adopted.wait()                     # nothing changes on words that may not be final
            if draft.adopted.is_set():
                return await draft.run_tool(name, args)
            return fiction.data_to_fiction(await run_tool(ctx, name, fiction.args_from_fiction(args)))
        window = [t for t in [*self.history[-(HISTORY_TURNS - 1):], Turn("user", text)]]
        while window[0].role != "user":
            window = window[1:]
        if self.ending or self._draft_state() != draft.state or (self.history and self.history[-1].role == "user"):
            return
        self.drafts, self.turn_drafts = self.drafts + 1, self.turn_drafts + 1
        ON_BACKUP.set(lambda: setattr(draft, "backup", True))
        draft.begin(self.llm.stream(fiction.to_fiction(system), self._for_model(window), tools))
        self.draft = draft

    def _take_draft(self, text: str) -> Draft | None:
        """The guess, if the final words and everything else are the same. Otherwise it is thrown away."""
        if self.draft_timer is not None:
            self.draft_timer.cancel()
        draft, self.draft = self.draft, None
        if draft is None:
            return None
        now = self._draft_state()
        said = now[-1][-1:] == (("user", text),)               # these words, and not joined to an unanswered turn
        if (draft.words == same_words(text) and said and draft.state == (*now[:-1], now[-1][:-1])
                and time.monotonic() - draft.started < PARTIAL_TTL_S):
            return draft
        draft.drop()
        return None

    def _drop_draft(self) -> None:
        if self.draft_timer is not None:
            self.draft_timer.cancel()
        if self.draft is not None:
            self.draft.drop()
            self.draft = None

    def _system_now(self) -> str:
        return self.system + (PLAIN_NOTE if self.plain else "") + (SLOW_NOTE if self.slow else "")

    def _for_model(self, window: list[Turn]) -> list[Turn]:
        return [Turn(t.role, fiction.to_fiction(self._without_private(t.text))) for t in window]

    async def _answer_pending(self, text: str, turn: int) -> str | None:
        """If a change is waiting and the caller gave a clear yes/no, apply it here."""
        if self.tool_ctx is None:
            return None
        if self.unanswered == turn - 1 and self.proposal is not None and self.proposal[0] == turn - 2 and confirm.classify(text) is not None \
                and (op := await db.pending_operation(self.tool_ctx.user_id, self.call_sid)) is not None:
            # Their answer was lost because something broke here. It is asked again, whole: a yes this late is not enough.
            await db.cancel_operation(op["id"], self.tool_ctx.user_id, self.call_sid)
            return await self._in_full(confirm.classify(text), op, turn)
        # A proposal is answerable only on the very next turn; drop older ones first, so a
        # later "yes" (to "want the news?") can't be taken as consent to it.
        await db.cancel_stale_operations(self.tool_ctx.user_id, self.call_sid, turn)
        answer = confirm.classify(text)
        cut_off = await db.pending_operation(self.tool_ctx.user_id, self.call_sid) if turn - 1 in self.interrupted_turns else None
        await db.cancel_turn_operations(self.tool_ctx.user_id, self.call_sid,
                                        sorted(t for t in self.interrupted_turns if t < turn))
        if answer is not None and cut_off is not None and self.proposal is not None and self.proposal[0] == turn - 1:
            return await self._in_full(answer, cut_off, turn)
        op = await db.pending_operation(self.tool_ctx.user_id, self.call_sid)
        if op is None:
            return None
        if self.told[0] == turn - 1 and not confirm.was_read_out(op["payload"], self.told[1]):
            # The model prepared a change and talked about something else. Whatever they say now isn't about the change.
            await db.cancel_operation(op["id"], self.tool_ctx.user_id, self.call_sid)
            if answer is not None and self.proposal is not None and self.proposal[0] == turn - 1:
                return await self._in_full(answer, op, turn)
            return None
        if answer is None:
            return None
        if answer == "no":
            await db.cancel_operation(op["id"], self.tool_ctx.user_id, self.call_sid)
            status = "cancelled"
        else:
            status, _ = await db.commit_operation(op["id"], self.tool_ctx.user_id, self.call_sid,
                                                  turn, MAX_ALERTS, MAX_WATCHLIST, MAX_HOLDINGS)
        self.closed_turn = turn
        log_event(log, "confirmation", call=self.call_sid, answer=answer, status=status)
        self.event("confirmation", answer=answer, status=status, page_only={"kept": op["kind"] not in ("verify_phone", "run_demo")})
        if status == "committed" and op["kind"] == "verify_phone":
            return await self._send_code()
        if status == "committed" and turn == self.turns:
            self._chime()
        if status == "committed":
            return confirm.describe(op["kind"], op["payload"], self.tool_ctx.can_call, await self._call_note())
        return confirm.reply(status)

    async def _in_full(self, answer: str, op: dict, turn: int) -> str:
        """They answered before they had heard the change. A no is a no. A yes can't count, because they don't
        know what to: the same change is proposed again and read out whole."""
        self.event("confirmation", answer=answer, status="cancelled" if answer == "no" else "cut_off")
        if answer == "no":
            return confirm.reply("cancelled")
        await db.create_operation("op_" + secrets.token_urlsafe(9), self.tool_ctx.user_id, self.call_sid,
                                  op["kind"], op["payload"], turn)
        self.proposal = (turn, self.proposal[1])
        return line("in_full").format(summary=self.proposal[1])

    async def _catch_up(self, text: str) -> str | None:
        """"What did I miss?" Alerts since we last talked, then the biggest moves now, then one question."""
        if self.tool_ctx is None or not confirm.classify_catch_up(text):
            return None
        self.event("catch_up")
        now, uid = time.time(), self.user_id
        scenario = await db.active_overrides(uid)
        first, mine = line("missed_unknown"), []
        if self._trusted:
            last, oldest = (await db.person_prefs(uid))["last_call_at"], now - CATCH_UP_DAYS * DAY
            known = last is not None and last > oldest
            about = {a["symbol"] for a in self.alerts}
            went_off = [r for r in await db.alert_history(uid, last if known else oldest)
                        if not (r["last_result"] == "answered" and r["symbol"] in about)]
            since = "Since we last talked" if known else "In the last seven days"
            names = [NAMES[r["symbol"]] for r in went_off]
            reached = any(r["last_result"] == "answered" for r in went_off)
            if not went_off:
                first = line("missed_none").format(since=since, other="other " if about else "")
            elif len(went_off) == 1:
                first = line("missed_one").format(since=since, stock=names[0],
                                                  reached="and I reached you" if reached else "but my call didn't reach you")
            else:
                first = line("missed_many").format(since=since, n=len(went_off), stocks=", ".join(dict.fromkeys(names)),
                                                   reached="" if reached else "and my calls didn't reach you").replace(", :", ":")
            await db.mark_missed_heard([m["id"] for m in await db.unheard_missed(uid, oldest)])
            mine = [*about, *(a["symbol"] for a in await db.list_alerts(uid)), *await db.list_watchlist(uid)]
        market = MockMarket()
        quotes = [market.quote(s, scenario) for s in dict.fromkeys(mine or STOCKS)]
        big = sorted((q for q in quotes if abs(q.change_pct) >= BIG_MOVE_PCT and q.symbol in NAMES),
                     key=lambda q: -abs(q.change_pct))[:2]
        if not big:
            spy = market.quote("SPY", scenario).change_pct
            way = "unchanged" if abs(spy) < 0.05 else f"{'down' if spy < 0 else 'up'} {abs(spy):.1f}%"
            return (f"{first} In simulated data there are no big moves today: the S and P 500 is {way}. "
                    "Anything you'd like to know?")
        self.recent_symbols = [q.symbol for q in big]
        self.discussed += self.recent_symbols
        await self._save_symbols()
        moves = " and ".join(f"{NAMES[q.symbol]} is {'down' if q.change_pct < 0 else 'up'} {abs(q.change_pct):.1f}%" for q in big)
        return f"{first} In simulated data, {moves} today. Want to know why {NAMES[big[0].symbol]} moved?"

    async def _since_when(self, text: str) -> str | None:
        """"When did it start falling?" The day as a short story, worked out here. None: not that, or not clear which stock."""
        if self.tool_ctx is None or (way := confirm.classify_since_when(text)) is None:
            return None
        symbols = find_symbols(text) or (["SPY"] if re.search(r"\bmarket\b|\bs (?:and|&) p\b", text, re.I) else
                                         self.recent_symbols[:1])
        if len(symbols) != 1:
            return None
        self.recent_symbols = [symbol] = symbols
        self.discussed.append(symbol)
        await self._save_symbols()
        self.event("since_when")
        scenario = await db.active_overrides(self.tool_ctx.user_id)
        _, said = await day_story(self.tool_ctx.user_id, symbol, scenario, way)
        return f"{said} {line('since_when_ask' if symbol != 'SPY' else 'since_when_ask_market')}"

    async def _offer_keypad(self) -> str:
        """After the second "I didn't catch that" in a row: another way in, instead of asking a third time."""
        if self.code_entry or self.judge_entry or self.judge_offer or self._pin_open() or (
                self.tool_ctx is not None and await db.pending_operation(self.tool_ctx.user_id, self.call_sid) is not None):
            return ""                                          # the keys mean something else right now
        stock = next((s for s in self.recent_symbols if s in NAMES and s != "SPY"), "NVDA")
        other = "AAPL" if stock != "AAPL" else "NVDA"
        self.menu = {"1": "How is the market today?", "2": clean(f"How is {NAMES[stock]} doing?"),
                     "3": clean(f"Alert me if {NAMES[stock]} drops 5 percent.")}
        self.event("menu")
        return clean(line("menu").format(stock=NAMES[stock], other=NAMES[other]))

    async def _save_symbols(self) -> None:
        if self.recent_symbols[:4] != self.saved_symbols:
            self.saved_symbols = self.recent_symbols[:4]
            await self._best_effort(db.save_live_symbols(self.call_sid, self.saved_symbols))

    async def _another_alert(self, gen: int, text: str, turn: int) -> str | None:
        """"Call me again if it drops another 2 percent": a price alert worked out from the price now, read
        back like any change and saved only after a yes. None: not that, or not clear which stock."""
        if self.tool_ctx is None or (wish := confirm.classify_another(text)) is None:
            return None
        direction, pct, name = wish
        symbols = find_symbols(name) if name else self.recent_symbols
        if len(symbols) != 1:
            return None
        self.recent_symbols = [symbol] = symbols
        self.discussed.append(symbol)
        await self._save_symbols()
        self.event("another_alert", percent=pct)
        if not ANOTHER_PCT[0] <= pct <= ANOTHER_PCT[1]:
            return line("another_range")
        self.tool_ctx.scenario = await db.active_overrides(self.tool_ctx.user_id)
        price = MockMarket().quote(symbol, self.tool_ctx.scenario).price
        target = round(price * (1 + (pct if direction == "up" else -pct) / 100), 2)
        result = await self._guarded_tool(self._turn_ctx(turn, text), gen, "propose_alert",
                                          {"symbol": symbol, "direction": direction, "target_price_usd": target})
        if result.get("error") == "alert_limit_reached":
            return line("alert_limit_reached")
        if result.get("status") != "awaiting_caller_confirmation":
            return None
        return line("another_ask").format(
            what="I can call you again" if self.tool_ctx.can_call else "I can save an alert for", stock=symbol,
            verb="rises" if direction == "up" else "falls", pct=f"{pct:g}%", price=f"${target:.2f}",
            side="more" if direction == "up" else "less")

    async def _without_model(self, gen: int, text: str, turn: int, half: bool = False) -> str:
        """The model gave no answer, or broke off in the middle of one. What the server knows itself it says itself."""
        known = None
        try:
            async with asyncio.timeout(TOOL_TIMEOUT_S):
                known = await self._known(gen, text, turn)
        except Exception as e:  # noqa: BLE001 - then there is only the apology
            log.warning("no answer of our own call=%s err=%s", self.call_sid, brief(e))
        if gen != self.generation:
            return ""
        gap = " " if self.streamed.get(gen, "").strip() and not self.streamed[gen].endswith(" ") else ""
        if known is not None:
            self.speechless = 0
            self.event("without_model", turn=turn)
            return gap + (f"{line('no_model_again')} " if half else "") + clean(known)
        self.speechless += 1
        return gap + line("no_model" if self.speechless > 1 else "no_model_half" if half else "fallback")

    async def _known(self, gen: int, text: str, turn: int) -> str | None:
        if self.tool_ctx is None:
            return None
        if self.proposal is not None and self.proposal[0] == turn and await db.pending_operation(self.tool_ctx.user_id, self.call_sid) is not None:
            return line("no_model_alert").format(summary=self.proposal[1])      # prepared before it failed
        ctx = self._turn_ctx(turn, text)
        if (wish := confirm.classify_alert(text)) is not None:
            symbols = find_symbols(wish[2]) if wish[2] else self.recent_symbols
            if len(symbols) != 1:
                return None
            self.recent_symbols = symbols
            result = await self._guarded_tool(ctx, gen, "propose_alert", {"symbol": symbols[0], "direction": wish[0], "threshold_pct": wish[1]})
            if result.get("error") == "alert_limit_reached":
                return line("alert_limit_reached")
            return line("no_model_alert").format(summary=result["summary"]) if result.get("status") == "awaiting_caller_confirmation" else None
        calls = plan(text, self.recent_symbols)
        asked = {n for n, _ in calls}
        if asked == {"list_alerts"}:
            return await self._alerts_in_words()
        symbols = ["SPY", "QQQ"] if "get_market_overview" in asked else [
            s for n, a in calls if n in ("get_quote", "compare_stocks") for k, s in a.items() if k.startswith("symbol")]
        if not symbols:
            return None
        ctx.scenario = await db.active_overrides(self.tool_ctx.user_id)
        quotes = [MockMarket().quote(s, ctx.scenario) for s in dict.fromkeys(symbols)]
        moves = ", and ".join(f"{_INDEX.get(q.symbol, q.name)} is {'down' if q.change_pct < 0 else 'up'} {abs(q.change_pct):.1f}% today"
                              + ("" if q.symbol in _INDEX else f", at ${q.price:.2f}") for q in quotes)
        return line("no_model_quote").format(moves=moves) + ("" if asked <= {"get_quote", "get_market_overview"} else " " + line("no_model_that_is_all"))

    async def _alerts_in_words(self) -> str:
        alerts = await db.list_alerts(self.tool_ctx.user_id)
        if not alerts:
            return line("keys_no_alerts")
        n = "1 alert" if len(alerts) == 1 else f"{len(alerts)} alerts"
        return f"You have {n}. " + " ".join(f"One goes off when {_alert_words(a)}." for a in alerts)

    async def _reply(self, gen: int, text: str, turn: int) -> None:
        """_respond has words for what usually goes wrong. This is for the rest: silence is never the answer."""
        try:
            await self._respond(gen, text, turn)
        except Exception as e:  # noqa: BLE001
            if gen == self.generation:
                if self.closed_turn != turn:
                    self.unanswered = turn
                await self.trouble(e)

    async def _respond(self, gen: int, text: str = "", turn: int | None = None) -> None:
        turn = self.turns if turn is None else turn
        t0 = time.perf_counter()
        self.last_reply = None                    # not repeatable until this one is finished
        filt = SpeechFilter()
        sent: list[str] = []
        self.streamed[gen] = ""
        nudged = False

        async def nudge() -> None:
            """Signs of life while the answer is late. Not part of the answer: they are kept out of
            the latency number, the history and "say that again"."""
            nonlocal nudged
            waited = 0.0
            for after, key in zip(self.nudge_s, NUDGE_LINES):
                await asyncio.sleep(after - waited)
                waited = after
                if sent or gen != self.generation:
                    return
                if not nudged:
                    nudged = True
                    self.event("slow", turn=turn)
                self._emit(gen, line(key) + " ", False)

        def emit(text: str, measured: bool = True) -> None:
            if not text:
                return
            if measured and not sent and text.strip():
                ms = (time.perf_counter() - t0) * 1000
                self.first_token_ms.append(ms)
                log_event(log, "first_token", call=self.call_sid, gen=gen, ms=round(ms))
                self.event("first_words", ms=round(ms), turn=turn, **({"over": True} if ms > FIRST_WORDS_TARGET_MS else {}))
            if text.strip():
                live.step(self.call_sid, "voice")
            sent.append(text)
            self.streamed[gen] = "".join(sent)
            self._emit(gen, text, False)

        def finish(spoken: str, more: str = "") -> None:
            """A whole reply that the server already has."""
            emit(spoken)
            self._emit(gen, self._keys_hint(spoken) + more, True)
            self.reply_turn[gen] = self._add("assistant", spoken)
            self.facts.heard(spoken)
            self._spoke(spoken)

        def nothing_said() -> bool:
            """"One sec." on its own is a promise, not an answer."""
            said = "".join(sent).strip()
            return said == FILLER.strip() or not any(ch.isalnum() for ch in said)

        draft = self._take_draft(text)
        nudger = asyncio.create_task(nudge())
        try:
            direct = await self._answer_pending(text, turn) or await self._from_keys(gen, text, turn) \
                or await self._another_alert(gen, text, turn) \
                or await self._since_when(text) \
                or await self._catch_up(text)
            if direct is not None:
                spoken = clean(direct)
                more = await self._best_effort(self._next_try(spoken, turn), "")
                if gen != self.generation:
                    return
                finish(spoken, more)
                return
            system, facts = self._system_now(), None
            if self.tool_ctx is not None:
                op = await db.pending_operation(self.tool_ctx.user_id, self.call_sid)
                term = asked_term(text)
                if op is None and term is not None:
                    # "What is an ETF?": the reviewed sentence is the whole answer, so say it now.
                    # With a change waiting, the model answers, because it has to ask again too.
                    if gen != self.generation:
                        return
                    log_event(log, "glossary", call=self.call_sid, gen=gen)
                    self.event("glossary")
                    finish(clean(lookup(term)))
                    return
                if op is not None and draft is not None:
                    draft.drop()
                    draft = None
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
                    self.tool_ctx.scenario = await db.active_overrides(self.tool_ctx.user_id)
                    turn_ctx = self._turn_ctx(turn, text)
                    calls = plan(text, self.recent_symbols)
                    if not calls and self.mode in ("alert", "guest_alert", "briefing") and self.turns == 1 \
                            and confirm.classify(text) == "yes":
                        # An alert ends with "Want the details?", a briefing with the market comparison: a
                        # bare "yes" should fetch what was offered right away.
                        tools_offered = ["get_market_context"] + ([] if self.mode == "briefing" else ["get_news"])
                        calls = [(t, {"symbol": sym}) for sym in self.recent_symbols[:2] for t in tools_offered]
                    if not calls and self.resumed and self.turns == 1 and confirm.classify(text) == "yes":
                        calls = [("get_quote", {"symbol": sym}) for sym in self.recent_symbols]   # "pick up there?"
                    speculative = False
                    if not calls and self.recent_symbols and self._said_yes_to_a_question(text):
                        # "Want the headlines or the market comparison?" -> "Yes": fetch both
                        # now, so the answer takes one model round trip instead of two.
                        sym = self.recent_symbols[0]
                        calls = [("get_market_context", {"symbol": sym}), ("get_news", {"symbol": sym})]
                        speculative = True
                    if calls:
                        ready = self._take_early(calls)
                        t1 = time.perf_counter()
                        facts = (turn_ctx, calls, speculative, ready)
                        if draft is None:                      # an early answer has them already
                            system, facts = system + await prefetch(*facts), None
                        if gen == self.generation:
                            self.event("lookup", page_only={"tools": [n for n, _ in calls]}, count=len(calls), early=len(ready),
                                       ms=round((time.perf_counter() - t1) * 1000))
                        live.step(self.call_sid, "data")
                        syms = [v for _, a in calls for k, v in a.items() if k.startswith("symbol")]
                        self.recent_symbols = list(dict.fromkeys(syms)) or self.recent_symbols
                        self.discussed += syms
                        await self._save_symbols()
                        log_event(log, "prefetch", call=self.call_sid, gen=gen, tools=[n for n, _ in calls],
                                  early=len(ready))
                        if ready:
                            self.event("prefetch_hit", tools=len(ready), turn=turn)
                    self._drop_early()
                tools = (lambda name, args, c=turn_ctx, g=gen: self._guarded_tool(c, g, name, args)) \
                    if self.tool_ctx else None
                window = self._for_model(self._window())
                ON_BACKUP.set(lambda: self.event("backup_model", turn=turn) if gen == self.generation else None)

                async def answer() -> AsyncIterator[str]:
                    if draft is not None:
                        started = False
                        if gen == self.generation:
                            self.event("early_answer", lead_ms=draft.adopt(tools), turn=turn)
                            if draft.backup:
                                self.event("backup_model", turn=turn)
                        try:
                            async for chunk in draft.read():
                                started = started or chunk != FILLER
                                yield chunk
                        except Exception as e:  # noqa: BLE001 - a guess that failed is no reason to fail the turn
                            if started:
                                raise
                            log.info("early answer failed call=%s err=%s", self.call_sid, type(e).__name__)
                        if draft.used_tool:
                            self.tool_gen = max(gen, self.tool_gen)
                        if started:
                            return
                    asked = system + (await prefetch(*facts) if facts is not None else "")
                    async for chunk in self.llm.stream(fiction.to_fiction(asked), window, tools):
                        yield chunk
                live.step(self.call_sid, "model")
                guard, promises, words, received = NumberGuard(self.facts, turn, self.recent_symbols), PromiseGuard(), answer(), 0
                async for chunk in words:
                    if gen != self.generation:
                        return
                    if nudged and chunk == FILLER and not sent:
                        continue                      # "One moment. One sec." is one too many
                    received += len(chunk)
                    emit(guard.feed(promises.feed(filt.feed(chunk))))
                    if received > MAX_ANSWER_CHARS:   # an answer that never ends: what was said so far is enough
                        await words.aclose()
                        filt = SpeechFilter()
                        break
                    if guard.stopped or promises.stopped:                 # a wrong number: what else it says is built on that
                        await words.aclose()
                        break
                emit(guard.feed(promises.feed(filt.flush()) + promises.flush()))
                emit(guard.flush())
                if promises.stopped and not guard.stopped:
                    emit(guard.joint() + line(promises.broke))
                    self.event("promise", kept=promises.broke, turn=turn)
                if guard.stopped and self.proposal is not None and self.proposal[0] == turn:
                    emit(guard.joint() + clean(line("in_full").format(summary=self.proposal[1])))
                if guard.checked or guard.fixed:
                    self.event("numbers", checked=guard.checked, fixed=guard.fixed, turn=turn)
            failed = nothing_said()
            if failed:
                emit(await self._without_model(gen, text, turn), measured=False)
            elif self.tool_gen != gen and not_understood("".join(sent).strip()):
                self.lost += 1
                self.event("not_understood", turn=turn)
                if self.lost >= 2 and (offer := await self._offer_keypad()) and gen == self.generation:
                    self.lost = 0
                    emit(" " + offer)
            else:
                self.lost = 0
            more = "" if failed else await self._best_effort(self._next_try("".join(sent), turn), "")
            if gen != self.generation:
                return
            self._emit(gen, self._keys_hint("".join(sent)) + more, True)
            self.reply_turn[gen] = self._add("assistant", "".join(sent).strip())
            self._spoke("".join(sent).strip())
            if not failed:
                self.speechless = 0
            elif self.speechless:
                self.last_reply = None            # "say that again" should mean the question, not the apology
            self.told = (turn, self.streamed.get(gen, ""))
            self.troubles = 0
            self.event("reply_done", turn=turn)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # timeout or model error: say something, keep the call alive
            log.warning("reply failed call=%s gen=%s err=%s", self.call_sid, gen, brief(e))
            if gen == self.generation:
                self.event("trouble", turn=turn)
                if self.closed_turn != turn:
                    self.unanswered = turn            # a yes or a no that did nothing may be said again
                if nothing_said() or not "".join(sent).rstrip().endswith((".", "!", "?")):
                    emit(await self._without_model(gen, text, turn, half=not nothing_said()), measured=False)
                if gen != self.generation:
                    return
                self._emit(gen, "", True)
                said = "".join(sent).strip()
                self.told = (turn, said)
                self.reply_turn[gen] = self._add("assistant", said)
                self._spoke(said)                 # the wait for the model was not the caller's silence
                if self.speechless:
                    self.last_reply = None
        finally:
            nudger.cancel()
            if draft is not None:
                draft.drop()

    # ---------------- limits & shutdown ----------------

    async def back_after_restart(self) -> None:
        """The server is new and knows only what the database kept. Say so, and don't pretend otherwise."""
        names = " and ".join(NAMES[s] for s in self.recent_symbols[:2] if s in NAMES)
        await self._say(line("cut_off_stock").format(stocks=names) if names else line("cut_off"))

    async def call_timer(self) -> None:
        await asyncio.sleep(self.max_seconds)
        await self.end("time_limit")

    async def end(self, reason: str, words: str | None = None) -> None:
        if self.ending:
            return
        self.ending = True
        self.end_reason = reason
        self.generation += 1
        await self._stop_current()
        over, self.practice = line("practice_over") if self.practice is not None else "", None
        try:
            recap = await self._recap() if reason in ("caller_goodbye", "time_limit", "turn_limit") else ""
            self._emit(None, over + recap + (words or line({"caller_goodbye": "goodbye_caller", "silence": "goodbye_silence",
                                   "voicemail": "goodbye_voicemail"}.get(reason, "goodbye"))), True)
        finally:                                               # whatever happens to the words, the line is not left open
            self.out.put_nowait((None, {"type": "end", "handoffData": json.dumps({"reason": reason})}))

    async def _best_effort(self, work, otherwise=None):
        """Something nice to have: if it fails, the call goes on without it."""
        try:
            return await work
        except Exception as e:  # noqa: BLE001
            log.warning("went on without it call=%s err=%s", self.call_sid, brief(e))
            return otherwise

    async def trouble(self, e: BaseException, speak: bool = True) -> None:
        """Something here broke while the caller was being served. They hear so and can say it again; only when it
        keeps breaking does the call end, with words. What was in the error is never said, shown or logged."""
        log.warning("trouble call=%s err=%s", self.call_sid, survived(e))
        with contextlib.suppress(Exception):
            self.event("trouble", turn=self.turns)
        if self.ending or not speak or self.held is not None:          # what is held is told by screen_watch
            return
        self.practice = None                                   # a real "sorry" ends the play
        self.interrupted_turns.add(self.turns)                 # "try that again" - "yes" must not answer an older question
        self.troubles += 1
        if self.troubles >= TROUBLES_MAX:
            await self.end("trouble", line("trouble_end"))
            return
        self.generation += 1
        await self._stop_current()
        self._emit(self.generation, line("trouble"), True)
        self.last_reply = None
        self.quiet_since, self.silence_asked = time.monotonic() + speech_seconds(line("trouble")), False

    async def _recap(self) -> str:
        """One line before the goodbye: what this call saved and what is still saved now. Never a reason not to say goodbye."""
        if self.tool_ctx is None:
            return ""
        try:
            return clean(await asyncio.wait_for(self._saved_here(), RECAP_WAIT_S))
        except Exception as e:  # noqa: BLE001
            log.warning("no recap call=%s err=%s", self.call_sid, type(e).__name__)
            return ""

    async def _saved_here(self) -> str:
        uid, can_call = self.tool_ctx.user_id, self.tool_ctx.can_call
        done = await db.committed_operations(self.call_sid)
        now: set[str] = set()
        if done:
            now = {f"{a['symbol']} earnings" if a["kind"] == "earnings" else _alert_words(a) for a in await db.list_alerts(uid)}
            now |= {f"{s} watched" for s in await db.list_watchlist(uid)} | {f"{h['symbol']} held {h['shares']:g}" for h in await db.list_holdings(uid)}
        parts: list[str] = []
        for op in done:
            p, kind = json.loads(op["payload"]), op["kind"]
            if kind in ("create_alert", "update_alert"):
                earnings = p.get("event") == "earnings"
                what = f"{p['symbol']} earnings" if earnings else alert_condition(p)
                if what not in now:
                    continue                                   # changed or deleted since
                when = f"the day before {p['symbol']}'s simulated earnings" if earnings else f"when {what}"
                parts.append(f"I'll call you {when}" if can_call else f"your alert for {when} is saved, but it won't ring this phone")
            elif kind == "watch_add" and f"{p['symbol']} watched" in now:
                parts.append(f"{NAMES[p['symbol']]} is on your watchlist")
            elif kind == "holding_set" and f"{p['symbol']} held {p['shares']:g}" in now:
                parts.append(f"I noted {p['shares']:g} shares of {NAMES[p['symbol']]}")
            elif kind == "schedule_briefing" and p["action"] == "schedule" and await db.pending_scheduled(uid) is not None:
                parts.append(f"I'll call you with a briefing {p['label']}")
            elif kind == "pause_alerts" and p["action"] == "pause":
                parts.append(f"no {p['symbol'] + ' alert calls' if p.get('symbol') else 'alert or briefing calls'} {p['label']}")
        parts = list(dict.fromkeys(parts))
        said, more = parts[:RECAP_MAX], len(parts) - RECAP_MAX
        text = line("recap").format(saved=", and ".join(said)) if said else ""
        if more > 0:
            text += line("recap_one_more") if more == 1 else line("recap_more").format(n=more)
        open_op = await db.pending_operation(uid, self.call_sid)
        if open_op is not None and open_op["kind"] != "verify_phone" and open_op["proposed_turn"] >= self.turns - 1:
            text += line("recap_unsaved")
        if text:
            self.event("recap", count=len(parts))
        return text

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
        self._drop_draft()
        if not self.events or self.events[-1]["kind"] != "ended":
            self.event("ended", reason=self.end_reason, turns=self.turns)
        self.out.put_nowait((None, None))
