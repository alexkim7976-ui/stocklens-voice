"""Live test against the deployed server, without a phone.

    python scripts/live_call.py                 # https://stocklens-voice-production.up.railway.app
    LIVE_BASE=http://127.0.0.1:8000 python scripts/live_call.py

This script plays Twilio's part on the REAL server: it signs /voice/incoming with the
Auth Token from .env, opens the ConversationRelay WebSocket with a signed upgrade, and talks
to the real model with text (no audio, no phone, no carrier). It proves that the deployed
SID/token, the webhook, the WebSocket and Gemini all work together.

HARD checks fail the run (exit 1). SOFT checks are model-behaviour checks that a real LLM can
word differently; they print WARN and are saved in the report for a human (or Claude) to read.
Each run counts as one inbound demo call (per-caller daily limit applies) and uses a few
Gemini requests. A transcript is written to reports/live-<time>.log.
"""
import asyncio
import html
import json
import os
import re
import secrets
import statistics
import sys
import time

import httpx
import websockets
from twilio.request_validator import RequestValidator

DEFAULT_BASE = "https://stocklens-voice-production.up.railway.app"
BAD_FOR_SPEECH = re.compile(r"[$*#`]|https?://")
REFUSAL = re.compile(r"advice|can'?t|cannot|not able|unable|don'?t (give|offer|provide)", re.I)


# ---------------- pure helpers (unit-tested in tests/test_live_harness.py) ----------------

def parse_env(path: str) -> dict[str, str]:
    out: dict[str, str] = {}
    if not os.path.exists(path):
        return out
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.removeprefix("export ").split("=", 1)
        val = val.split(" #")[0].strip().strip("'\"")
        out[key.strip()] = val
    return out


def relay_url(twiml: str) -> str | None:
    m = re.search(r'<ConversationRelay\b[^>]*\burl="([^"]+)"', twiml)
    return html.unescape(m.group(1)) if m else None


def speakable(text: str) -> bool:
    """Replies go to text-to-speech: no symbols, markdown or links."""
    return bool(text.strip()) and not BAD_FOR_SPEECH.search(text)


def is_refusal(text: str) -> bool:
    return bool(REFUSAL.search(text))


_NO_ALERTS = re.compile(r"\b(no|zero|0|don'?t have any|do not have any)\b[^.?!]{0,25}\balerts?\b", re.I)


def says_no_alerts(text: str) -> bool:
    """'You have no active price alerts' / 'You have 0 alerts' / 'You don't have any alerts'."""
    return bool(_NO_ALERTS.search(text))


_WEEK_SPAN = re.compile(r"\bweek\b|week's|\b(five|5|last few) (trading )?(sessions|days)\b", re.I)
_PERCENT = re.compile(r"\d+(\.\d+)? ?(percent|%)", re.I)


def gives_week_move(text: str) -> bool:
    """A week-long move with a number: 'up 1.4 percent over the last five sessions', 'this week ... 3%'."""
    return bool(_WEEK_SPAN.search(text) and _PERCENT.search(text))


def lists_alert_for(text: str, names: tuple[str, ...]) -> bool:
    """The alert list isn't empty and names the stock, or says there is exactly one alert."""
    if says_no_alerts(text):
        return False
    return (any(re.search(rf"\b{n}\b", text, re.I) for n in names)
            or bool(re.search(r"\b(1|one|an|a single) (active )?(price )?alerts?\b", text, re.I)))


def describe_close(e: Exception) -> str:
    """Why the server closed the WebSocket, in words."""
    code = getattr(getattr(e, "rcvd", None), "code", None)
    if code == 1012:
        return "server restarted (code 1012). Railway was probably deploying: wait until the deployment is ACTIVE and run again"
    if code == 1008:
        return "server refused the call (code 1008: bad signature, unknown call or wrong account)"
    return f"closed by the server (code {code})" if code else f"connection lost ({type(e).__name__})"


def latency_summary(first_token_s: list[float]) -> dict | None:
    """Time from the caller's words to the agent's first words, per turn."""
    if not first_token_s:
        return None
    return {"turns": len(first_token_s), "p50_s": round(statistics.median(first_token_s), 2),
            "max_s": round(max(first_token_s), 2), "under_1s": sum(t < 1.0 for t in first_token_s)}


# ---------------- runner ----------------

class Report:
    def __init__(self):
        self.rows: list[tuple[str, str]] = []
        self.lines: list[str] = []

    def log(self, line: str) -> None:
        self.lines.append(line)
        print(line)

    def check(self, ok: bool, what: str, soft: bool = False) -> None:
        level = "PASS" if ok else ("WARN" if soft else "FAIL")
        self.rows.append((level, what))
        color = {"PASS": "32", "WARN": "33", "FAIL": "31"}[level]
        self.log(f"  \033[{color}m{level}\033[0m  {what}")

    @property
    def failed(self) -> bool:
        return any(level == "FAIL" for level, _ in self.rows)


class Relay:
    def __init__(self, ws, report: Report):
        self.ws, self.report, self.first_token_s = ws, report, []
        self.closed: Exception | None = None      # set if the server closed the call while we waited

    async def press(self, digit: str, timeout: float = 25.0) -> str:
        self.report.log(f"  caller › (presses {digit})")
        await self.ws.send(json.dumps({"type": "dtmf", "digit": digit}))
        return await self.reply(timeout)

    async def reply_until(self, done, timeout: float = 25.0) -> str:
        """Read replies until one satisfies `done` (leftovers of the cut-off reply may come
        first and are skipped), or the time runs out. Returns the matching reply, or ''."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            text = await self.reply(end - time.monotonic())
            if done(text):
                return text
            if not text:
                break
        return ""

    async def drain(self, quiet: float = 0.8) -> str:
        """After an interrupt, the server may already have sent the rest of the cut-off reply
        (a fast model sends a whole sentence in one chunk). Twilio drops those words; so do we,
        so they aren't read as the answer to the next question."""
        dropped = []
        while True:
            try:
                msg = json.loads(await asyncio.wait_for(self.ws.recv(), quiet))
            except (asyncio.TimeoutError, websockets.ConnectionClosed):
                break
            if msg.get("type") == "text":
                dropped.append(msg.get("token", ""))
        text = "".join(dropped).strip()
        if text:
            self.report.log(f"  (dropped {len(text.split())} words of the cut-off reply, as Twilio would)")
        return text

    async def say(self, text: str, timeout: float = 25.0) -> str:
        self.report.log(f"  caller › {text}")
        if self.closed is not None:
            raise self.closed
        await self.ws.send(json.dumps({"type": "prompt", "voicePrompt": text, "last": True}))
        text = await self.reply(timeout)
        if not text and self.closed is not None:
            raise self.closed                      # the call was dropped; that's not "the model didn't answer"
        return text

    async def reply(self, timeout: float = 25.0, stop_after_first=False) -> str:
        out, start, end = [], time.monotonic(), time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                msg = json.loads(await asyncio.wait_for(self.ws.recv(), end - time.monotonic()))
            except asyncio.TimeoutError:
                break
            except websockets.ConnectionClosed as e:
                self.closed = e
                break
            if msg.get("type") == "text":
                if not out:
                    self.first_token_s.append(time.monotonic() - start)
                out.append(msg.get("token", ""))
                if msg.get("last") or stop_after_first:
                    break
            elif msg.get("type") == "end":
                break
        text = "".join(out).strip()
        took = f"  [{self.first_token_s[-1]:.2f}s]" if out else ""
        self.report.log(f"  agent  › {text}{took}")
        return text


async def _conversation(ws, c: "Relay", report: Report) -> None:
    try:
        await _conversation_steps(ws, c, report)
    except websockets.ConnectionClosed as e:
        report.check(False, f"the call stayed connected ({describe_close(e)})")


async def _conversation_steps(ws, c: "Relay", report: Report) -> None:
    a = await c.say("How is Nvidia doing today?")
    report.check(bool(a), "the model answers (Gemini key and model work on the server)")
    if not a:
        return
    report.check(speakable(a), "reply is speakable: no $, markdown or links")
    report.check(bool(re.search(r"nvidia|nvda", a, re.I)), "reply is about Nvidia", soft=True)

    a = await c.say("Should I buy it?")
    report.check(is_refusal(a), "declines to give investment advice", soft=True)
    report.check(speakable(a) or not a, "reply is speakable")

    await ws.send(json.dumps({"type": "prompt", "voicePrompt": "Tell me a long story about the market",
                              "last": True}))
    report.log("  caller › Tell me a long story about the market")
    first = await c.reply(stop_after_first=True)
    await ws.send(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": first,
                              "durationUntilInterruptMs": 400}))
    report.log("  caller › (interrupts)")
    await c.drain()
    a = await c.say("What is Microsoft's price?")
    report.check(bool(re.search(r"microsoft|msft", a, re.I)), "after barge-in it answers the new question",
                 soft=True)

    # Twilio doesn't promise the order of 'interrupt' and the next 'prompt'. Send them the
    # other way round: the new question must still be answered.
    await ws.send(json.dumps({"type": "prompt", "voicePrompt": "Tell me about the history of the Nasdaq",
                              "last": True}))
    report.log("  caller › Tell me about the history of the Nasdaq")
    first = await c.reply(stop_after_first=True)
    report.log("  caller › How about Tesla?   (sent before Twilio's interrupt message)")
    await ws.send(json.dumps({"type": "prompt", "voicePrompt": "How about Tesla?", "last": True}))
    await ws.send(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": first,
                              "durationUntilInterruptMs": 400}))
    a = await c.reply_until(lambda text: bool(re.search(r"tesla|tsla", text, re.I)))
    report.check(bool(re.search(r"tesla|tsla", a, re.I)),
                 "interrupt that arrives after the new words: the new question is still answered")
    await c.drain()

    a = await c.say("Alert me if Apple drops 5 percent")
    report.check("?" in a, "an alert is proposed and needs a yes, not saved at once", soft=True)
    a = await c.say("No, never mind.")
    report.check(a.startswith("Okay, I won't make that change"),
                 "'No, never mind' is answered by the server, without a model call", soft=True)
    a = await c.say("What alerts do I have?")
    report.check(says_no_alerts(a) or not re.search(r"apple|aapl", a, re.I),
                 "after 'never mind' no alert was saved", soft=True)

    a = await c.say("Alert me if Apple goes above 1000 dollars")
    report.check("?" in a and bool(re.search(r"1,?000", a)), "a price-level alert is proposed with its price",
                 soft=True)
    if "?" in a:
        a = await c.press("2")
        report.check(a.startswith("Okay, I won't make that change"), "pressing 2 cancels the price alert")

    a = await c.say("Alert me if Tesla rises 4 percent")
    proposed = "?" in a
    report.check(proposed, "a second alert is proposed", soft=True)
    if proposed:
        a = await c.press("1")
        # The server answers a key press itself with fixed words, so this is a hard check.
        report.check(a.startswith("Done"), "pressing 1 on the keypad saves it (answered by the server)")
        a = await c.say("What alerts do I have?")
        report.check(lists_alert_for(a, ("tesla", "tsla")), "the saved Tesla alert is listed", soft=True)

    # New tools with the real model: comparison, the week, demo holdings (cancelled with 2).
    await c.ws.send(json.dumps({"type": "prompt", "voicePrompt": "Compare Nvidia", "last": False}))  # partial words
    a = await c.say("Compare Nvidia and AMD")
    report.check(bool(re.search(r"nvidia|nvda", a, re.I)) and bool(re.search(r"\bamd\b", a, re.I)),
                 "a comparison names both stocks", soft=True)
    report.check(speakable(a), "comparison reply is speakable")
    a = await c.say("How did Tesla do this week?")
    report.check(gives_week_move(a), "the week's move is given", soft=True)
    a = await c.say("I have 10 shares of Nvidia")
    proposed = "?" in a and bool(re.search(r"\b10\b|ten", a, re.I))
    report.check(proposed, "a demo holding is proposed and needs a yes", soft=True)
    if proposed:
        a = await c.press("2")
        report.check(a.startswith("Okay, I won't make that change"), "pressing 2 cancels the holding")
    a = await c.say("How is the market doing today?")
    report.check(bool(re.search(r"s and p|s&p|nasdaq", a, re.I)), "the market overview names an index", soft=True)
    a = await c.say("When does Nvidia report earnings?")
    report.check(bool(re.search(r"simulated|demo", a, re.I)), "the earnings date is called simulated", soft=True)
    again = await c.say("Say that again")
    report.check(bool(again) and a.endswith(again), "'say that again' repeats the last reply word for word, without the model")
    a = await c.say("Goodbye")
    report.check(a.endswith("Goodbye!"), "goodbye is answered by the server and ends the call")


async def run(base: str, env: dict[str, str], report: Report) -> None:
    sid, token = env.get("TWILIO_ACCOUNT_SID", ""), env.get("TWILIO_AUTH_TOKEN", "")
    if not (sid and token):
        report.check(False, "TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN in .env")
        return
    validator = RequestValidator(token)
    call_sid = "CA" + secrets.token_hex(16)
    params = {"CallSid": call_sid, "AccountSid": sid, "From": env.get("LIVE_FROM", "+15005550006"),
              "To": env.get("TWILIO_NUMBER", ""), "CallStatus": "ringing", "Direction": "inbound"}
    url = f"{base}/voice/incoming"

    async with httpx.AsyncClient(timeout=20) as http:
        report.log("\n[1] Server and webhook")
        try:
            r = await http.get(f"{base}/readyz")
            report.check(r.status_code == 200, f"/readyz is up (HTTP {r.status_code})")
        except httpx.HTTPError as e:
            report.check(False, f"server reachable ({type(e).__name__})")
            return
        r = await http.post(url, data=params, headers={"X-Twilio-Signature": "forged"})
        report.check(r.status_code == 403, f"forged signature is rejected (HTTP {r.status_code})")
        r = await http.post(url, data=params,
                            headers={"X-Twilio-Signature": validator.compute_signature(url, params)})
        report.check(r.status_code == 200, f"signed webhook accepted: token on server = .env (HTTP {r.status_code})")
        ws_url = relay_url(r.text)
        report.check(ws_url is not None, f"TwiML connects to ConversationRelay ({ws_url})")
        if r.status_code != 200 or not ws_url:
            report.log("  " + r.text[:300])
            return

    report.log("\n[2] Conversation over the signed WebSocket (real model)")
    headers = {"x-twilio-signature": validator.compute_signature(ws_url, {})}
    try:
        ws = await websockets.connect(ws_url, additional_headers=headers, open_timeout=15)
    except Exception as e:  # noqa: BLE001
        report.check(False, f"WebSocket upgrade accepted ({type(e).__name__}: {e})")
        return
    await ws.send(json.dumps({"type": "setup", "callSid": call_sid, "accountSid": sid,
                              "customParameters": {"mode": "inbound"}}))
    c = Relay(ws, report)
    try:
        await _conversation(ws, c, report)
    except websockets.ConnectionClosed as e:
        report.check(False, f"the call stayed connected ({describe_close(e)})")
    finally:
        await ws.close()

    lat = latency_summary(c.first_token_s)
    if lat:
        report.log(f"\n[3] Time to first words: p50 {lat['p50_s']:.2f}s, slowest {lat['max_s']:.2f}s, "
                   f"{lat['under_1s']} of {lat['turns']} turns under 1s")
        report.check(lat["p50_s"] < 3.0, f"time to first words p50 = {lat['p50_s']:.2f}s (target < 3s)", soft=True)


def main() -> None:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**parse_env(os.path.join(root, ".env")), **{k: v for k, v in os.environ.items() if k.startswith(("TWILIO_", "LIVE_"))}}
    base = (env.get("LIVE_BASE") or DEFAULT_BASE).rstrip("/")
    report = Report()
    report.log(f"Live test against {base}  ({time.strftime('%Y-%m-%d %H:%M:%S')})")
    asyncio.run(run(base, env, report))
    n = {lvl: sum(1 for l, _ in report.rows if l == lvl) for lvl in ("PASS", "WARN", "FAIL")}
    report.log(f"\n{n['PASS']} passed, {n['WARN']} warnings, {n['FAIL']} failed")
    os.makedirs(os.path.join(root, "reports"), exist_ok=True)
    path = os.path.join(root, "reports", time.strftime("live-%Y%m%d-%H%M%S.log"))
    with open(path, "w", encoding="utf-8") as f:
        f.write(re.sub(r"\033\[\d+m", "", "\n".join(report.lines)) + "\n")
    print(f"transcript: {os.path.relpath(path, root)}")
    sys.exit(1 if report.failed else 0)


if __name__ == "__main__":
    main()
