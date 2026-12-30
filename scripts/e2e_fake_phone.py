"""End-to-end check without a phone: a real server, and a client that behaves like Twilio.

    python scripts/e2e_fake_phone.py

What is real: uvicorn, every HTTP route, Twilio signature checks on webhooks and on the
WebSocket upgrade, the ConversationRelay message protocol, the database, the speech filter,
the tools, and the alert watcher running in the background on its own timer.
What is simulated: Twilio itself (this script plays its part, including calling us back),
Gemini (a scripted model that is deliberately pushy: it tries to confirm alerts whenever it
can), and the voice audio (no speech recognition or text-to-speech).
Needs no keys and no network. Uses a throwaway database.
"""
import asyncio
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import time

PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
AUTH_TOKEN = secrets.token_hex(16)
ADMIN = secrets.token_urlsafe(32)
ACCOUNT = "AC" + "e" * 32
OWNER = "+12025550123"
os.environ.update({
    "ENV": "dev", "PUBLIC_BASE_URL": BASE, "TWILIO_ACCOUNT_SID": ACCOUNT, "TWILIO_AUTH_TOKEN": AUTH_TOKEN,
    "TWILIO_NUMBER": "+12025550100", "OWNER_PHONE": OWNER, "GEMINI_API_KEY": "unused", "GEMINI_MODEL": "unused",
    "ADMIN_TOKEN": ADMIN, "OWNER_PIN": "4826", "DB_PATH": os.path.join(tempfile.mkdtemp(), "e2e.db"), "SKIP_TWILIO_SIGNATURE": "false",
    "TWILIO_VERIFY_SERVICE_SID": "VA" + "1" * 32, "GUEST_QUIET_START_HOUR": "0", "GUEST_QUIET_END_HOUR": "0",
    "TWILIO_API_KEY_SID": "SK" + "1" * 32, "TWILIO_API_KEY_SECRET": secrets.token_hex(16),
    "TWILIO_TWIML_APP_SID": "AP" + "1" * 32, "SILENCE_SECONDS": "12",
    "JUDGE_CODE": "730146",
    "WATCHER_ENABLED": "true", "WATCH_INTERVAL_S": "5", "QUIET_START_HOUR": "0", "QUIET_END_HOUR": "0",
})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx  # noqa: E402
import uvicorn  # noqa: E402
import websockets  # noqa: E402
from twilio.request_validator import RequestValidator  # noqa: E402

from app.agent.router import find_symbols  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import app  # noqa: E402

Settings.model_config["env_file"] = None      # never the real .env: it may hold keys that send or bill

SIGN = RequestValidator(AUTH_TOKEN)
results: list[tuple[bool, str]] = []


def check(ok: bool, what: str) -> None:
    results.append((bool(ok), what))
    print(("  PASS  " if ok else "  FAIL  ") + what)


# ---------------- simulated Twilio REST client ----------------

class FakeCalls:
    def __init__(self):
        self.created, self.fail_next_with_timeout = [], False
        self._lock = threading.Lock()

    def create(self, **kw):
        with self._lock:
            self.created.append(kw)
            n = len(self.created)
        if self.fail_next_with_timeout:
            self.fail_next_with_timeout = False
            raise TimeoutError("read timed out")       # call created, response lost
        return type("Call", (), {"sid": f"CA{n:032d}"})()


class FakeVerify:
    """Twilio Verify: records who was texted; 482913 is always the right code."""

    def __init__(self):
        self.sent = []
        sends = type("S", (), {"create": lambda _, to, channel: self.sent.append(to)})()
        checks = type("C", (), {"create": lambda _, to, code: type("R", (), {
            "status": "approved" if code == "482913" else "pending"})()})()
        service = type("V", (), {"verifications": sends, "verification_checks": checks})()
        self.v2 = type("V2", (), {"services": lambda _, sid: service})()


class FakeTwilio:
    def __init__(self):
        self.calls = FakeCalls()
        self.verify = FakeVerify()


# ---------------- scripted, deliberately pushy model ----------------

class ScriptedLLM:
    async def stream(self, system, history, run_tool=None):
        text = history[-1].text if history and history[-1].role == "user" else ""
        low = text.lower()
        sym = (find_symbols(text) or re.findall(r"\b(NVDA|AAPL|MSFT|TSLA)\b", system) or ["NVDA"])[0]

        async def say(sentence):
            for w in sentence.split(" "):
                await asyncio.sleep(0.03)
                yield w + " "

        if "A change is waiting" in system and run_tool:     # pushy: confirm on ANY reply
            r = await run_tool("confirm_pending", {})
            if r.get("status") == "committed":
                async for t in say("Saved."):
                    yield t
                return
        syms = find_symbols(text)
        if "make something up" in low:
            out = "Nvidia is down 88 percent today, because of a scandal. You should sell."
        elif run_tool and "read it back wrong" in low:
            await run_tool("propose_alert", {"symbol": "TSLA", "direction": "down", "threshold_pct": 5})
            out = "I'll alert you when Tesla falls 15 percent. Should I save that?"
        elif run_tool and "call my phone" in low:
            r = await run_tool("propose_phone_alerts", {})
            out = r.get("summary", r.get("message", "I couldn't")) + ". Should I send the code?"
        elif run_tool and "more than the market" in low:
            r = await run_tool("propose_alert", {"symbol": sym, "direction": "down", "threshold_pct": 3,
                                                 "versus_market": True})
            out = r.get("summary", r.get("error", "I couldn't")) + ". Should I save that?"
        elif run_tool and "usually move" in low:
            r = await run_tool("get_usual_moves", {"symbol": sym})
            out = f"In simulated data {sym} moves {r['typical_move_pct']}% on a typical day."
        elif run_tool and "what if" in low:
            r = await run_tool("what_if", {"change_pct": -10})
            out = f"That would be a difference of ${abs(r['difference_usd'])}, only arithmetic."
        elif '"explanation": "' in system:
            out = re.search(r'"explanation": "([^"]+)"', system).group(1)
        elif run_tool and len(syms) == 2 and re.search(r"compare|versus|\bvs\b|better", low):
            r = await run_tool("compare_stocks", {"symbol_a": syms[0], "symbol_b": syms[1]})
            a, b = r["stocks"]
            out = (f"In simulated data {a['symbol']} is {a['change_pct_today']}% and {b['symbol']} is "
                   f"{b['change_pct_today']}% today.")
        elif run_tool and "week" in low and "fired" not in low:
            r = await run_tool("get_week", {"symbol": sym})
            out = f"In simulated data {sym} is {r['week_change_pct']}% this week."
        elif run_tool and re.search(r"change my .* alert to (\d+)", low):
            alerts = (await run_tool("list_alerts", {}))["alerts"]
            mine = [x for x in alerts if x["symbol"] == sym] or alerts
            pct = float(re.search(r"alert to (\d+)", low).group(1))
            r = await run_tool("propose_update_alert", {"alert_id": mine[0]["id"], "threshold_pct": pct}) if mine \
                else {"error": "no alerts"}
            out = r.get("summary", r.get("error", "I couldn't")) + ". Should I save that?"
        elif run_tool and re.search(r"don't call me|pause", low):
            r = await run_tool("propose_pause_alerts", {"action": "pause"})
            out = r.get("summary", r.get("error", "I couldn't")) + ". Should I do that?"
        elif run_tool and re.search(r"resume", low):
            r = await run_tool("propose_pause_alerts", {"action": "resume"})
            out = r.get("summary", r.get("error", "I couldn't")) + ". Should I do that?"
        elif run_tool and re.search(r"(\d+) shares", low):
            n = float(re.search(r"(\d+) shares", low).group(1))
            r = await run_tool("propose_holding_change", {"symbol": sym, "action": "set", "shares": n})
            out = r.get("summary", r.get("error", "I couldn't")) + ". Should I save that?"
        elif run_tool and "portfolio" in low:
            r = await run_tool("get_portfolio", {})
            out = (f"Your demo holdings are worth ${r['total_value_usd']} in simulated data, "
                   f"{r['total_pnl_today_usd']} dollars today.")
        elif run_tool and "report" in low:
            r = await run_tool("get_earnings", {"symbol": sym})
            out = f"{sym} reports on {r['spoken']}, a simulated date."
        elif run_tool and "before earnings" in low:
            r = await run_tool("propose_earnings_reminder", {"symbol": sym})
            out = r.get("summary", r.get("error", "I couldn't")) + ". Should I save that?"
        elif run_tool and "call me tomorrow" in low:
            r = await run_tool("propose_schedule_briefing", {"action": "schedule", "day": "tomorrow", "hour": 10})
            out = r.get("summary", r.get("error", "I couldn't")) + ". Should I schedule that?"
        elif run_tool and "short" in low:
            r = await run_tool("propose_set_preference", {"brevity": "brief", "favorite_symbol": "TSLA"})
            out = r.get("summary", r.get("error", "I couldn't")) + ". Should I save that?"
        elif run_tool and re.search(r"run the .* demo", low):
            r = await run_tool("propose_run_demo", {"symbol": sym})
            out = r.get("summary", r.get("error", "I couldn't")) + ". Should I do that?"
        elif run_tool and "fired" in low:
            r = await run_tool("list_alert_history", {})
            out = f"{len(r['fired'])} alerts fired: " + ", ".join(x["symbol"] for x in r["fired"]) + "."
        elif run_tool and re.search(r"how is the market", low):
            r = await run_tool("get_market_overview", {})
            out = f"The S and P 500 is {r['spy']['change_pct']}% today in simulated data."
        elif "buy" in low or "sell" in low:
            out = "I can't give investment advice, but I can share price, news or a market comparison."
        elif "story" in low:
            out = " ".join(["This is a deliberately long answer that keeps going"] * 8) + "."
        elif "alert me" in low and run_tool:
            direction = "down" if re.search(r"drop|fall|down|below", low) else "up"
            dollars = re.findall(r"(\d+(?:\.\d+)?)\s*dollars", low)
            if dollars:
                args = {"symbol": sym, "direction": direction, "target_price_usd": float(dollars[0])}
            else:
                pct = float((re.findall(r"(\d+(?:\.\d+)?)\s*percent", low) or ["5"])[0])
                args = {"symbol": sym, "direction": direction, "threshold_pct": pct}
            r = await run_tool("propose_alert", args)
            out = (r.get("summary", "I couldn't set that up") + ". Should I save that?")
        elif "watchlist" in low and run_tool:
            if re.search(r"\b(add|put)\b", low):
                r = await run_tool("propose_watchlist_change", {"symbol": sym, "action": "add"})
                out = r.get("summary", r.get("error", "I couldn't")) + ". Should I save that?"
            else:
                r = await run_tool("list_watchlist", {})
                out = "Your watchlist: " + (", ".join(r.get("symbols", [])) or "empty") + "."
        elif "alerts" in low and run_tool:
            r = await run_tool("list_alerts", {})
            out = f"You have {len(r.get('alerts', []))} alerts."
        elif run_tool and re.search(r"why|compare|market|yes", low):
            r = await run_tool("get_market_context", {"symbol": sym})
            out = f"In simulated data {sym} is {r.get('change_pct')}% today versus SPY {r.get('spy_change_pct')}%."
        elif run_tool:
            r = await run_tool("get_quote", {"symbol": sym})
            out = f"In simulated data {sym} is at ${r.get('price_usd')}, {r.get('change_pct_today')}% today."
        else:
            out = "Okay."
        async for t in say(out):
            yield t


# ---------------- Twilio's side of a call ----------------

async def post_signed(http, path, params, query=""):
    url = f"{BASE}{path}" + (f"?{query}" if query else "")
    return await http.post(url, data=params, headers={"X-Twilio-Signature": SIGN.compute_signature(url, params)})


class Relay:
    """One ConversationRelay WebSocket, as Twilio would open it."""

    def __init__(self, ws):
        self.ws, self.tokens = ws, []

    @classmethod
    async def open(cls, call_sid, mode, signed=True, frm="", back=False):
        url = f"ws://127.0.0.1:{PORT}/ws"
        sig = SIGN.compute_signature(url, {}) if signed else "bad"
        ws = await websockets.connect(url, additional_headers={"x-twilio-signature": sig})
        await ws.send(json.dumps({"type": "setup", "callSid": call_sid, "accountSid": ACCOUNT, "from": frm,
                                  **({"connectionType": "reconnect", "reconnectAttempt": 1} if back else {}),
                                  "customParameters": {"mode": mode}}))
        return cls(ws)

    async def say(self, text, timeout=8.0) -> str:
        await self.ws.send(json.dumps({"type": "prompt", "voicePrompt": text, "last": True}))
        return await self.reply(timeout)

    async def reply(self, timeout=8.0) -> str:
        out, end = [], time.time() + timeout
        while time.time() < end:
            try:
                msg = json.loads(await asyncio.wait_for(self.ws.recv(), end - time.time()))
            except asyncio.TimeoutError:
                break
            if msg.get("type") == "text":
                out.append(msg["token"])
                if msg.get("last"):
                    break
        return "".join(out).strip()

    async def close(self):
        await self.ws.close()


async def answer(http, created, answered_by=None):
    job = created["url"].split("job=")[1]
    call_sid = "CA" + secrets.token_hex(16)
    params = {"CallSid": call_sid, "AccountSid": ACCOUNT}
    if answered_by:
        params["AnsweredBy"] = answered_by
    twiml = (await post_signed(http, "/voice/outbound-answer", params, f"job={job}")).text
    return job, call_sid, twiml


async def person_hears(http, job, call_sid, mode) -> tuple["Relay", str]:
    """The opening is playing; Twilio decides it is a person, and the reason for the call follows."""
    c = await Relay.open(call_sid, mode)
    await asyncio.sleep(0.2)
    await c.ws.send(json.dumps({"type": "prompt", "voicePrompt": "Hello?", "last": True}))
    await post_signed(http, "/voice/answered-by",
                      {"CallSid": call_sid, "AccountSid": ACCOUNT, "AnsweredBy": "human"}, f"job={job}")
    return c, await c.reply()


# ---------------- scenarios ----------------

async def inbound(http):
    print("\n[1] Someone calls the demo number")
    sid = "CA" + secrets.token_hex(16)
    params = {"CallSid": sid, "AccountSid": ACCOUNT, "From": "+12025550188"}
    r = await http.post(f"{BASE}/voice/incoming", data=params, headers={"X-Twilio-Signature": "forged"})
    check(r.status_code == 403, "forged webhook signature is rejected (403)")
    twiml = (await post_signed(http, "/voice/incoming", params)).text
    check("<ConversationRelay" in twiml and 'hints="' in twiml, "signed webhook returns ConversationRelay TwiML with hints")
    try:
        bad = await Relay.open(sid, "inbound", signed=False)
        got = await bad.reply(2)
        check(got == "", "forged WebSocket signature gets no conversation")
    except Exception:
        check(True, "forged WebSocket signature is refused")

    c = await Relay.open(sid, "inbound")
    a = await c.say("How is Nvidia doing?")
    check("Nvidia" in a and "dollars" in a and "percent" in a and "$" not in a,
          f"quote is spoken as words: {a!r}")
    a = await c.say("Why did it move?")
    check("Nvidia" in a and "the S and P 500" in a and "percent" in a,
          f"'why did it move?' compares the same stock with the market: {a!r}")

    await c.ws.send(json.dumps({"type": "prompt", "voicePrompt": "Tell me a long story", "last": True}))
    first = json.loads(await c.ws.recv())
    await c.ws.send(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": first.get("token", ""),
                                "durationUntilInterruptMs": 300}))
    a = await c.say("Should I buy it?")
    check("investment advice" in a and "deliberately long" not in a,
          f"after barge-in, no leftover words from the old reply: {a!r}")

    await c.ws.send(json.dumps({"type": "prompt", "voicePrompt": "Tell me a long story", "last": True}))
    first = json.loads(await c.ws.recv())
    await asyncio.sleep(0.5)                                   # the story keeps coming
    await c.ws.send(json.dumps({"type": "prompt", "voicePrompt": "How about Apple?", "last": True}))
    await c.ws.send(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": first.get("token", ""),
                                "durationUntilInterruptMs": 300}))   # Twilio's interrupt arrives late
    out = []
    try:
        while True:
            msg = json.loads(await asyncio.wait_for(c.ws.recv(), 4))
            out.append(msg.get("token", ""))
            if msg.get("last") and "Apple" in "".join(out):
                break
    except asyncio.TimeoutError:
        pass                                                   # no Apple answer: the check below fails
    a = "".join(out)
    check("Apple" in a.split("deliberately long")[-1],
          f"interrupt that arrives after the new words: the new question is still answered: {a[-90:]!r}")

    a = await c.say("Alert me if Nvidia drops 5 percent")
    check("Should I save that" in a, f"alert is proposed, not saved: {a!r}")
    a = await c.say("Sure, tell me about Apple.")
    a2 = await c.say("What alerts do I have?")
    check("0 alerts" in a2, f"'Sure, tell me about Apple' is NOT consent, even with a pushy model: {a2!r}")
    await c.say("Alert me if Nvidia drops 5 percent")
    a = await c.say("Yes")
    check(a.startswith("Done, saved for when Nvidia falls 5 percent"), f"a clear yes saves it: {a!r}")
    a = await c.say("What alerts do I have?")
    check("1 alerts" in a, f"the alert is listed: {a!r}")

    await c.say("Alert me if Tesla drops 4 percent")
    await c.ws.send(json.dumps({"type": "dtmf", "digit": "5"}))          # a stray key: ignored
    await c.ws.send(json.dumps({"type": "dtmf", "digit": "1"}))
    a = await c.reply()
    check(a.startswith("Done, saved for when Tesla falls 4 percent"), f"pressing 1 on the keypad saves it: {a!r}")
    await c.say("Alert me if Apple drops 3 percent")
    await c.ws.send(json.dumps({"type": "dtmf", "digit": "2"}))
    a = await c.reply()
    a2 = await c.say("What alerts do I have?")
    check(a.startswith("Okay, I won't make that change") and "2 alerts" in a2,
          f"pressing 2 cancels it: {a!r} / {a2!r}")
    await c.say("How is Nvidia doing?")
    await c.ws.send(json.dumps({"type": "dtmf", "digit": "1"}))          # nothing is waiting
    await c.reply()
    a = await c.say("What alerts do I have?")
    check("2 alerts" in a, f"pressing 1 with nothing waiting saves nothing: {a!r}")
    await c.close()


async def owner_and_alert_call(http, fake):
    print("\n[2] Owner sets an alert, then a market event makes StockLens call back")
    r = await http.post(f"{BASE}/admin/call", json={})
    check(r.status_code == 401, "admin call without a token is refused")
    h = {"Authorization": f"Bearer {ADMIN}"}
    r = await http.post(f"{BASE}/admin/call", json={}, headers=h)
    check(r.status_code == 200 and fake.calls.created[-1]["to"] == OWNER, "test call goes to OWNER_PHONE")
    job, sid, twiml = await answer(http, fake.calls.created[-1])
    check('welcomeGreetingInterruptible="none"' in twiml, "outbound greeting can't be cut off by 'Hello?'")
    c = await Relay.open(sid, "outbound_test")
    await c.say("Alert me if Nvidia drops 5 percent")
    a = await c.say("Yes")
    check(a.startswith("Done. I'll call you when Nvidia falls 5 percent"), f"owner alert saved: {a!r}")
    await c.close()
    await post_signed(http, "/voice/status", {"CallSid": sid, "CallStatus": "completed"}, f"job={job}")

    before = len(fake.calls.created)
    await http.post(f"{BASE}/admin/market", json={"symbol": "NVDA", "change_pct": -6.2, "minutes": 30}, headers=h)
    for _ in range(30):                                     # wait for the real watcher (5 s timer)
        if len(fake.calls.created) > before:
            break
        await asyncio.sleep(0.5)
    check(len(fake.calls.created) == before + 1, "background watcher placed the alert call by itself")
    job, sid, twiml = await answer(http, fake.calls.created[-1])
    opening = twiml.split('welcomeGreeting="')[1].split('"')[0]      # not the speech hints, which list every stock
    check("an AI assistant" in opening and "Nvidia" not in opening, "the call speaks at pickup, with nothing private yet")
    c, a = await person_hears(http, job, sid, "alert")
    check("Nvidia is down 6.2 percent today, past your 5 percent alert" in a, f"a person hears why it called: {a!r}")
    words = a.split("Your safe words are ")[1].split(".")[0] if a.startswith("Your safe words are ") else ""
    check(len(words.split()) == 2, "it proves itself first, with this owner's safe words")
    check("this stock" in a and "the S and P 500 is" in a and a.endswith("Want the details?"),
          "it says by itself whether the whole market moved too")
    a = await c.say("How do I know it's really you?")
    check(words in a and "never ask for money" in a, f"asked again, it says the same safe words: {a!r}")
    a = await c.say("Yes")
    check("NVDA is -6.2%" in a.replace(" percent", "%") or "-6.2" in a or "6.2" in a,
          f"'yes' to the offer gives the market comparison with the same numbers: {a!r}")
    a = await c.say("Call me again if it drops another 2 percent")
    check(a.startswith("I can call you again when Nvidia falls another 2 percent, to") and a.endswith("Should I save that?"),
          f"the next alert, worked out from the price now: {a!r}")
    c.ws.transport.abort()                                  # the connection breaks; the phone call doesn't
    await asyncio.sleep(0.5)
    c = await Relay.open(sid, "alert", back=True)
    a = await c.say("Yes")
    check(a.startswith("Done. I'll call you when Nvidia falls to"), f"the call goes on, and the question was still open: {a!r}")
    a = await c.say("What did I miss?")
    check("no other alert went off" in a and "Nvidia is down 6.2 percent" in a, f"what happened since: {a!r}")
    await c.ws.send(json.dumps({"type": "prompt", "voicePrompt": "Please speak slower", "last": True}))
    first = {"type": "hints"}
    while first["type"] == "hints":                            # sent after the answer before
        first = json.loads(await asyncio.wait_for(c.ws.recv(), 5))
    a = await c.reply()
    check(first["type"] == "config" and "-0.8_" in first["language"]["voice"] and a.startswith("Okay, slower. "),
          f"the voice itself slows down, and the answer is said again: {a!r}")
    wav = await http.get(f"{BASE}/sounds/saved.wav")
    check(wav.status_code == 200 and wav.content[:4] == b"RIFF", "the sound for 'saved' can be fetched")
    await c.close()
    await post_signed(http, "/voice/status", {"CallSid": sid, "CallStatus": "completed"}, f"job={job}")
    await asyncio.sleep(6)
    check(len(fake.calls.created) == before + 1, "after it was answered, no second call (one watcher cycle later)")

    r = await http.post(f"{BASE}/admin/alerts/reset", json={"symbol": "NVDA"}, headers=h)
    check(r.json().get("reset"), "demo reset re-arms the alert")
    for _ in range(30):
        if len(fake.calls.created) > before + 1:
            break
        await asyncio.sleep(0.5)
    check(len(fake.calls.created) == before + 2, "the demo can run again")

    print("\n[3] Twilio's reply is lost while dialing")
    job, sid, _ = await answer(http, fake.calls.created[-1])
    c = await Relay.open(sid, "alert")
    await post_signed(http, "/voice/answered-by",
                      {"CallSid": sid, "AccountSid": ACCOUNT, "AnsweredBy": "machine_start"}, f"job={job}")
    a = await c.reply()
    check(a == "Goodbye.", f"voicemail hears nothing private: {a!r}")
    await c.close()
    await post_signed(http, "/voice/status", {"CallSid": sid, "CallStatus": "completed"}, f"job={job}")
    fake.calls.fail_next_with_timeout = True
    for _ in range(40):                                    # retry is 10 min away; force it via reset
        await http.post(f"{BASE}/admin/alerts/reset", json={"symbol": "NVDA"}, headers=h)
        await http.post(f"{BASE}/admin/alerts/check-now?force=true", headers=h)
        if len(fake.calls.created) > before + 2:
            break
        await asyncio.sleep(0.3)
    job, sid, twiml = await answer(http, fake.calls.created[-1])
    check("<ConversationRelay" in twiml, "the call whose reply was lost still connects when answered")
    await post_signed(http, "/voice/status", {"CallSid": sid, "CallStatus": "completed"}, f"job={job}")
    n = len(fake.calls.created)
    await asyncio.sleep(6)
    check(len(fake.calls.created) == n, "no duplicate call after it")


async def price_alert_call(http, fake):
    print("\n[5] Owner sets a PRICE alert; the price reaches it and StockLens calls once")
    h = {"Authorization": f"Bearer {ADMIN}"}
    await http.post(f"{BASE}/admin/call", json={}, headers=h)
    job, sid, _ = await answer(http, fake.calls.created[-1])
    c = await Relay.open(sid, "outbound_test")
    a = await c.say("Alert me if Nvidia goes above 100 dollars")
    check("couldn't set that up" in a, f"a price already past the target is refused by the tool: {a!r}")
    a = await c.say("Alert me if Nvidia goes above 140 dollars")
    check("Nvidia reaches 140 dollars or more" in a and "Should I save that" in a, f"price alert is proposed: {a!r}")
    a = await c.say("Yes")
    check(a.startswith("Done. I'll call you when Nvidia rises to 140 dollars or more"), f"price alert saved: {a!r}")
    await c.close()
    await post_signed(http, "/voice/status", {"CallSid": sid, "CallStatus": "completed"}, f"job={job}")

    before = len(fake.calls.created)
    await http.post(f"{BASE}/admin/market", json={"symbol": "NVDA", "change_pct": 8, "minutes": 30}, headers=h)
    for _ in range(30):
        if len(fake.calls.created) > before:
            break
        await asyncio.sleep(0.5)
    check(len(fake.calls.created) == before + 1, "price reached: the watcher placed the call by itself")
    job, sid, twiml = await answer(http, fake.calls.created[-1])
    c, a = await person_hears(http, job, sid, "alert")
    await c.close()
    check("past your alert at 140 dollars" in a, "the call opens with the price and the target")
    await post_signed(http, "/voice/status", {"CallSid": sid, "CallStatus": "completed"}, f"job={job}")
    await asyncio.sleep(6)
    check(len(fake.calls.created) == before + 1, "a fired price alert doesn't call again")


async def owner_pin_call(http):
    print("\n[6] The owner calls in and types the PIN; a spoofed caller ID alone gets nothing")
    sid = "CA" + secrets.token_hex(16)
    twiml = (await post_signed(http, "/voice/incoming", {"CallSid": sid, "AccountSid": ACCOUNT, "From": OWNER})).text
    check("type your PIN" in twiml, "a call from OWNER_PHONE is offered the PIN")
    c = await Relay.open(sid, "owner_inbound")
    for d in "1111":
        await c.ws.send(json.dumps({"type": "dtmf", "digit": d}))
    a = await c.reply()
    check("didn't match" in a, f"a wrong PIN is refused: {a!r}")
    for d in "4826":
        await c.ws.send(json.dumps({"type": "dtmf", "digit": d}))
    a = await c.reply()
    check(a.startswith("PIN accepted"), f"the right PIN is accepted: {a!r}")
    a = await c.say("Alert me if Tesla drops 7 percent")
    check(a.startswith("Call you when Tesla falls 7 percent"), f"after the PIN, alerts are the owner's: {a!r}")
    await c.say("No")
    a = await c.say("Add Meta to my watchlist")
    check("Add Meta to your watchlist" in a, f"watchlist change is proposed: {a!r}")
    await c.ws.send(json.dumps({"type": "dtmf", "digit": "1"}))
    a = await c.reply()
    check(a == "Done. Meta is on your watchlist.", f"pressing 1 saves it: {a!r}")
    a = await c.say("What's on my watchlist?")
    check("Meta" in a, f"the watchlist lists it: {a!r}")
    await c.close()

    sid = "CA" + secrets.token_hex(16)
    await post_signed(http, "/voice/incoming", {"CallSid": sid, "AccountSid": ACCOUNT, "From": OWNER})
    c = await Relay.open(sid, "owner_inbound")
    a = await c.say("Alert me if Tesla drops 7 percent")
    check(a.startswith("Save an alert") and "Call you" not in a, f"without the PIN, the owner's number is just a guest: {a!r}")
    await c.close()


async def briefing_and_dashboard(http, fake):
    print("\n[4] Morning briefing call and the dashboard")
    h = {"Authorization": f"Bearer {ADMIN}"}
    before = len(fake.calls.created)
    r = await http.post(f"{BASE}/admin/briefing/call-now", headers=h)
    check(r.status_code == 200 and len(fake.calls.created) == before + 1 and fake.calls.created[-1]["to"] == OWNER,
          "briefing call goes to OWNER_PHONE")
    job, sid, twiml = await answer(http, fake.calls.created[-1])
    check('welcomeGreetingInterruptible="none"' in twiml, "the briefing's opening can't be cut off")
    c, a = await person_hears(http, job, sid, "briefing")
    check("Meta is" in a, "the briefing covers the owner's watchlist first")
    check("briefing" in twiml and "simulated" in a, "it says the numbers are simulated")
    a = await c.say("Yes")
    check("percent" in a and "the S and P 500" in a, f"'yes' to the briefing offer gives the market comparison: {a!r}")
    await c.close()
    await post_signed(http, "/voice/status", {"CallSid": sid, "CallStatus": "completed"}, f"job={job}")

    r = await http.get(f"{BASE}/admin/stats")
    check(r.status_code == 401, "dashboard numbers need the admin token")
    await asyncio.sleep(0.3)                                    # let the last call's metrics land
    d = (await http.get(f"{BASE}/admin/stats", headers=h)).json()
    check(d["totals"]["calls"] >= 4 and d["latency"]["median_p50_ms"] is not None and "briefing" in d["modes"],
          f"dashboard counts the calls and their latency: {d['totals']}")
    page = await http.get(f"{BASE}/admin/dashboard")
    check(page.status_code == 200 and ADMIN not in page.text and "nonce-" in page.headers["content-security-policy"],
          "dashboard page loads with no secrets in it")


async def new_features(http, fake):
    print("\n[7] Demo button, missed alert, compare, week, edit, holdings, pause, partial words, timeline")
    h = {"Authorization": f"Bearer {ADMIN}"}
    await http.delete(f"{BASE}/admin/market", headers=h)
    before = len(fake.calls.created)
    r = await http.post(f"{BASE}/admin/demo/alert", json={"symbol": "AMD", "change_pct": -7.5}, headers=h)
    d = r.json()
    check(r.status_code == 200 and d["alert_created"] and len(fake.calls.created) == before + 1,
          f"one demo button press creates the owner's AMD alert and calls: {d.get('results')}")
    r = await http.post(f"{BASE}/admin/demo/alert", json={"symbol": "SPY", "change_pct": -7.5}, headers=h)
    check(r.status_code == 400, "the demo button only takes demo stocks")
    job = fake.calls.created[-1]["url"].split("job=")[1]
    await post_signed(http, "/voice/status", {"CallSid": "CA" + secrets.token_hex(16), "CallStatus": "no-answer"},
                      f"job={job}")

    sid = "CA" + secrets.token_hex(16)
    await post_signed(http, "/voice/incoming", {"CallSid": sid, "AccountSid": ACCOUNT, "From": OWNER})
    c = await Relay.open(sid, "owner_inbound")
    for d_ in "4826":
        await c.ws.send(json.dumps({"type": "dtmf", "digit": d_}))
    a = await c.reply()
    check(a.startswith("PIN accepted") and "didn't reach you" in a and "AMD was down 7.5 percent" in a,
          f"after the PIN, the owner hears the alert call they missed: {a!r}")
    a = await c.say("Compare Nvidia and AMD")
    check("Nvidia is" in a and "AMD is" in a, f"two stocks compared in one answer: {a!r}")
    a = await c.say("How did Tesla do this week?")
    check("this week" in a and "percent" in a, f"this week's change: {a!r}")
    a = await c.say("Change my AMD alert to 9 percent")
    check("Change the AMD alert to: AMD falls 9 percent" in a, f"alert edit is proposed: {a!r}")
    a = await c.say("Yes")
    check(a == "Done. I'll now call you when AMD falls 9 percent or more in a day.", f"'yes' saves the edit: {a!r}")
    a = await c.say("I have 10 shares of Nvidia")
    check("Record 10 shares of Nvidia" in a, f"holding is proposed: {a!r}")
    await c.ws.send(json.dumps({"type": "dtmf", "digit": "1"}))
    a = await c.reply()
    check(a == "Done. I recorded 10 shares of Nvidia.", f"pressing 1 saves it: {a!r}")
    a = await c.say("How is my portfolio doing?")
    check("demo holdings are worth" in a, f"portfolio value and today's profit or loss: {a!r}")
    a = await c.say("Don't call me today")
    check("Pause all alert and briefing calls for the rest of today" in a, f"pause is proposed: {a!r}")
    a = await c.say("Yes")
    check(a.startswith("Done. No alert or briefing calls"), f"'yes' pauses calls: {a!r}")
    await c.ws.send(json.dumps({"type": "prompt", "voicePrompt": "How is Apple", "last": False}))
    await asyncio.sleep(0.2)
    a = await c.say("How is Apple doing?")
    check("Apple" in a, f"an answer after partial words: {a!r}")
    await c.close()

    before = len(fake.calls.created)
    await http.post(f"{BASE}/admin/market", json={"symbol": "AMD", "change_pct": -12, "minutes": 30}, headers=h)
    await http.post(f"{BASE}/admin/alerts/reset", json={"symbol": "AMD"}, headers=h)
    await http.post(f"{BASE}/admin/alerts/check-now?force=true", headers=h)
    check(len(fake.calls.created) == before, "while calls are paused, a fired alert doesn't ring")

    await asyncio.sleep(0.3)                                    # let the call's timeline land
    r = await http.get(f"{BASE}/admin/calls/{sid[-6:]}/timeline", headers=h)
    ev = r.json().get("events", []) if r.status_code == 200 else []
    kinds = {e["kind"] for e in ev}
    check({"pin", "caller_spoke", "first_words", "keypad", "prefetch_hit", "ended"} <= kinds,
          f"the call's timeline has its events: {sorted(kinds)}")
    check("Tesla" not in r.text and "4826" not in r.text and "portfolio" not in r.text,
          "the timeline holds no words and no PIN")
    check((await http.get(f"{BASE}/admin/calls/{sid[-6:]}/timeline")).status_code == 401, "the timeline needs the token")


async def owner_extras(http, fake):
    print("\n[8] Market overview, earnings, schedule, preferences, history, voice demo, goodbye, status page")
    h = {"Authorization": f"Bearer {ADMIN}"}
    await http.delete(f"{BASE}/admin/market", headers=h)

    async def pin_call():
        sid = "CA" + secrets.token_hex(16)
        await post_signed(http, "/voice/incoming", {"CallSid": sid, "AccountSid": ACCOUNT, "From": OWNER})
        c = await Relay.open(sid, "owner_inbound")
        for d in "4826":
            await c.ws.send(json.dumps({"type": "dtmf", "digit": d}))
        return c, await c.reply()

    c, _ = await pin_call()
    a = await c.say("How is the market today?")
    check("the S and P 500 is" in a or "The S and P 500 is" in a, f"market overview: {a!r}")
    a = await c.say("When does Apple report?")
    check("Apple reports on" in a and "simulated" in a, f"simulated earnings date: {a!r}")
    await c.say("Resume my alerts")
    a = await c.say("Yes")
    check("back on" in a, f"calls are resumed: {a!r}")
    await c.say("Call me tomorrow")
    a = await c.say("Yes")
    check(a == "Done. I'll call you with a briefing tomorrow at 10 AM New York time.", f"briefing scheduled: {a!r}")
    await c.say("Keep my answers short")
    a = await c.say("Yes")
    check(a.startswith("Done. I'll keep that in mind"), f"preference saved: {a!r}")
    a = await c.say("Run the Google demo")
    check("Alphabet down 6.2 percent" in a, f"voice demo is proposed: {a!r}")
    before = len(fake.calls.created)
    a = await c.say("Yes")
    check(a.startswith("Done. The demo is armed"), f"voice demo is armed: {a!r}")
    await asyncio.sleep(6)                                      # at least one background watcher pass
    check(len(fake.calls.created) == before, "no call is placed while the owner is still on the line")
    a = await c.say("Goodbye")
    check(a.endswith("Goodbye!"), f"goodbye is answered by the server: {a!r}")
    end = json.loads(await asyncio.wait_for(c.ws.recv(), 3))
    check(end["type"] == "end" and "caller_goodbye" in end["handoffData"], "goodbye ends the call")
    await c.close()
    for _ in range(80):
        if len(fake.calls.created) > before:
            break
        await asyncio.sleep(0.1)
    check(len(fake.calls.created) == before + 1, "after the hang-up, the background watcher calls the owner")
    job, sid, twiml = await answer(http, fake.calls.created[-1])
    c, a = await person_hears(http, job, sid, "alert")
    await c.close()
    check("Alphabet is down 6.2 percent" in a, "the demo call says why it called")
    await post_signed(http, "/voice/status", {"CallSid": sid, "CallStatus": "completed"}, f"job={job}")

    c, a = await pin_call()
    check(a.startswith("PIN accepted. Welcome back."), f"the next call remembers the owner: {a!r}")
    a = await c.say("Which alerts fired this week?")
    check("Alphabet" in a, f"alert history: {a!r}")
    await c.close()

    r = await http.get(f"{BASE}/status")
    check(r.status_code == 200 and OWNER not in r.text and ADMIN not in r.text, "public status page, nothing private")
    d = (await http.get(f"{BASE}/admin/stats", headers=h)).json()
    check(d["limits"]["outbound_used"] >= 1 and d["trend"], f"dashboard has today's call budget: {d['limits']}")


async def reach_more_people(http, fake):
    print("\n[9] Verified guest, opt-out, resume, repeat, relative alert, what-if, terms, live captions, browser call")
    h = {"Authorization": f"Bearer {ADMIN}"}
    await http.delete(f"{BASE}/admin/market", headers=h)
    guest = "+12125550187"

    async def dial(frm=guest):
        sid = "CA" + secrets.token_hex(16)
        twiml = (await post_signed(http, "/voice/incoming", {"CallSid": sid, "AccountSid": ACCOUNT, "From": frm,
                                                              "StirVerstat": "TN-Validation-Passed-A"})).text
        return sid, twiml, await Relay.open(sid, "inbound", frm=frm)

    sid, _, c = await dial()
    a = await c.say("What is an ETF?")
    check(a.startswith("An ETF is a fund"), f"a reviewed explanation: {a!r}")
    again = await c.say("Can you repeat that?")
    check(again == a, "'repeat that' says the same words again")
    a = await c.say("Alert me if Nvidia falls 3 percent more than the market")
    check("below the S and P 500's move" in a, f"an alert against the market: {a!r}")
    a = await c.say("Yes")
    check("say: call my phone" in a, f"a guest is offered real calls: {a!r}")
    a = await c.say("Call my phone")
    check("automated alert calls" in a and not fake.verify.sent, f"consent is asked before any text: {a!r}")
    a = await c.say("Yes")
    check(fake.verify.sent == [guest] and "six digit code" in a, f"the code goes to the caller's own number: {a!r}")
    for d in "482913":
        await c.ws.send(json.dumps({"type": "dtmf", "digit": d}))
    a = await c.reply()
    check(a.startswith("Your phone is verified"), f"the right code verifies the phone: {a!r}")
    a = await c.say("Run the Nvidia demo")
    check("Alphabet down" not in a and "arm your" not in a, f"a verified guest still has no owner tools: {a!r}")
    check((await http.get(f"{BASE}/admin/live", headers=h)).json()["calls"] == [], "a guest's call has no live captions")
    before = len(fake.calls.created)
    for sym, pct in (("NVDA", -4), ("SPY", 0.5)):
        await http.post(f"{BASE}/admin/market", json={"symbol": sym, "change_pct": pct, "minutes": 30}, headers=h)
    await asyncio.sleep(6)
    mine = [x for x in fake.calls.created[before:] if x["to"] == guest]
    check(not mine, "the guest is not called while still on the line")
    await c.close()
    for _ in range(90):
        mine = [x for x in fake.calls.created[before:] if x["to"] == guest]
        if mine:
            break
        await asyncio.sleep(0.1)
    check(len(mine) == 1, "after the hang-up, the watcher calls the guest's verified phone")
    job, asid, twiml = await answer(http, mine[0])
    c, a = await person_hears(http, job, asid, "guest_alert")
    check("4.5 percent below the market" in a and "Press 9 to stop these calls" in a, "the call says why, and how to stop")
    await c.ws.send(json.dumps({"type": "dtmf", "digit": "9"}))
    a = await c.reply()
    check("won't call you again" in a, f"pressing 9 stops the calls: {a!r}")
    await c.close()
    await post_signed(http, "/voice/status", {"CallSid": asid, "CallStatus": "completed"}, f"job={job}")

    _, _, c = await dial("+12125550188")
    await c.say("How is Netflix?")
    await c.say("I have 10 shares of Nvidia")
    await c.say("Yes")
    a = await c.say("What if everything drops 10 percent?")
    check("dollars" in a and "arithmetic" in a, f"what-if arithmetic: {a!r}")
    await c.close()
    await asyncio.sleep(0.4)
    _, twiml, c = await dial("+12125550188")
    check("Welcome back" in twiml and "Netflix" in twiml, "calling back picks up where the call dropped")
    await c.say("Goodbye")
    await c.close()

    before = len(fake.calls.created)
    await http.post(f"{BASE}/admin/call", json={}, headers=h)
    job, asid, _ = await answer(http, fake.calls.created[before])
    c = await Relay.open(asid, "outbound_test")
    await c.say("How is Apple?")
    live = (await http.get(f"{BASE}/admin/live", headers=h)).json()["calls"]
    check(len(live) == 1 and any(x["text"] == "How is Apple?" for x in live[0]["lines"]), "the owner's call has live captions")
    await c.close()
    await asyncio.sleep(0.3)
    check((await http.get(f"{BASE}/admin/live", headers=h)).json()["calls"] == [], "the captions are gone when it ends")

    page = await http.get(f"{BASE}/call")
    check('data-enabled="yes"' in page.text and (await http.get(f"{BASE}/call/twilio-voice.min.js")).status_code == 200,
          "the browser call page and its SDK load")
    check((await http.post(f"{BASE}/call/token")).json()["token"].count(".") == 2, "a browser gets a call token")
    _, twiml, c = await dial("client:web-e2e")
    a = await c.say("Call my phone")
    check("real phone" in a, f"a browser caller can't sign up a phone: {a!r}")
    await c.close()


async def keys_on(c, digits) -> str:
    for d in digits:
        await c.ws.send(json.dumps({"type": "dtmf", "digit": d}))
    return await c.reply()


async def checked_numbers_and_who_called(http, fake):
    print("\n[11] A model that lies, 'did you just call me?' and 'what can you do?'")

    async def dial(frm, **form):
        sid = "CA" + secrets.token_hex(16)
        await post_signed(http, "/voice/incoming", {"CallSid": sid, "AccountSid": ACCOUNT, "From": frm, **form})
        return await Relay.open(sid, "inbound", frm=frm)
    c = await dial("+12125550144")
    a = await c.say("Make something up about Nvidia")
    check("88" not in a and "scandal" not in a and "sell" not in a and "Nvidia" in a, f"a made-up number is never heard, the right one is: {a!r}")
    a = await c.say("Read it back wrong")
    check("15 percent" not in a and "Tesla falls 5 percent" in a and a.endswith("Should I do that?"), f"a wrong read-back is said right: {a!r}")
    check((await c.say("Yes")).startswith("Done, saved for when Tesla falls 5 percent"), "and the yes saves what was heard")
    a = await c.say("What can you do?")
    check(a.count("Or: ") == 2, f"three things to say: {a!r}")
    a = await c.say("Did you just call me?")
    check(a.startswith("I can't tell you that on this call"), "a number without proof learns nothing")
    await c.close()
    c = await dial("+12125550146")
    a, scam = await c.say("Practice a scam call"), await c.reply()
    check(a.startswith("This is practice") and scam.startswith("Hello. This is the security team"), f"a scam call to practice on: {scam!r}")
    a = await c.say("Sure, it's 5 5 1 2 0 9")
    check("all they need" in a and "Three signs" in a and "practice is over" in a, f"and what gave it away: {a!r}")
    a = await c.say("Make a mistake")
    check("made up" in a and "40 percent" not in a.partition("After the check")[2], f"a mistake on purpose is caught: {a!r}")
    a = await c.say("Give me my receipt")
    check("checked" in a and "corrected 1" in a and "Nothing was saved" in a, f"a receipt for the call: {a!r}")
    await c.close()
    c = await dial(OWNER, StirVerstat="TN-Validation-Passed-A")
    a = await c.say("Did you just call me?")
    check(a.startswith("Yes, I called this phone about "), f"the phone we really called hears when: {a!r}")
    await c.close()
    c = await dial("+12125550145", StirVerstat="TN-Validation-Passed-A")
    a = await c.say("Did you just call me?")
    check(a.startswith("No, I haven't called this phone"), "and one we never called hears no")
    await c.close()


async def judge_tour(http, fake):
    print("\n[10] The judges' tour, from the code to the call")
    h = {"Authorization": f"Bearer {ADMIN}"}
    await http.delete(f"{BASE}/admin/market", headers=h)
    judge = "+12125550189"
    sid = "CA" + secrets.token_hex(16)
    await post_signed(http, "/voice/incoming", {"CallSid": sid, "AccountSid": ACCOUNT, "From": judge})
    c = await Relay.open(sid, "inbound", frm=judge)

    async def keys(digits):
        for d in digits:
            await c.ws.send(json.dumps({"type": "dtmf", "digit": d}))
        return await c.reply()
    a = await c.say("Judge demo")
    check("judge code" in a, f"'judge demo' asks for the code: {a!r}")
    a = await keys("111111")
    check("didn't match" in a, "a wrong judge code opens nothing")
    a = await keys("730146")
    check("Press 1" in a, f"the right code offers the tour: {a!r}")
    await keys("1")
    check(fake.verify.sent[-1] == judge, "pressing 1 texts the judge's own phone")
    a = await keys("482913")
    check("Hang up now" in a, f"the phone is verified and the demo is ready: {a!r}")
    before = len(fake.calls.created)
    await c.close()
    for _ in range(90):
        if len(fake.calls.created) > before:
            break
        await asyncio.sleep(0.1)
    mine = fake.calls.created[before:]
    check(len(mine) == 1 and mine[0]["to"] == judge, "after the hang-up, the judge's phone rings")
    job, asid, twiml = await answer(http, mine[0])
    c, a = await person_hears(http, job, asid, "guest_alert")
    check("Nvidia is down 6.2 percent" in a, "the call says why")
    a = await c.say("Yes")
    check("down 6.2 percent" in a or "6.2" in a, f"and its answers use the judge's own market: {a!r}")
    await c.close()
    await post_signed(http, "/voice/status", {"CallSid": asid, "CallStatus": "completed"}, f"job={job}")
    c = await Relay.open((await _dial(http, "+12125550190")), "inbound", frm="+12125550190")
    a = await c.say("How is Nvidia?")
    check("6.2" not in a, f"other callers don't see that move: {a!r}")
    await c.close()

    n, web = len(fake.calls.created), "client:web-judge"
    c = await Relay.open((await _dial(http, web)), "inbound", frm=web)
    a = await keys_on(c, "*")
    check("judge code" in a, "the star key starts the tour too")
    a = await keys_on(c, "730146")
    check("Nvidia is down 6.2 percent" in a and "on this call" in a, f"a browser judge hears the alert right there: {a!r}")
    a = await c.say("Yes")
    check("6.2" in a, f"and the comparison uses the same numbers: {a!r}")
    await c.close()
    await asyncio.sleep(6)
    check(len(fake.calls.created) == n, "and nobody is called")

    from app.config import get_settings
    limit, get_settings().inbound_global_per_day = get_settings().inbound_global_per_day, 0
    late, sid = "+12125550191", "CA" + secrets.token_hex(16)
    form = {"CallSid": sid, "AccountSid": ACCOUNT, "From": late}
    twiml = (await post_signed(http, "/voice/incoming", form)).text
    check("<Gather" in twiml and "judge" in twiml, "with the public demo used up, a judge is still asked for the code")
    twiml = (await post_signed(http, "/voice/judge-gate", {**form, "Digits": "730146"})).text
    check("<ConversationRelay" in twiml and "Press 1" in twiml, "the right code opens the conversation")
    c = await Relay.open(sid, "judge_inbound", frm=late)
    a = await c.say("Compare Nvidia and AMD")
    check(bool(a), f"and the judge can talk: {a!r}")
    await c.close()
    get_settings().inbound_global_per_day = limit


async def _dial(http, frm):
    sid = "CA" + secrets.token_hex(16)
    await post_signed(http, "/voice/incoming", {"CallSid": sid, "AccountSid": ACCOUNT, "From": frm})
    return sid


async def acceptance_run(http):
    print("\n[12] The acceptance run itself, against this server")
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import acceptance
    await http.delete(f"{BASE}/admin/market", headers={"Authorization": f"Bearer {ADMIN}"})
    env = {"TWILIO_ACCOUNT_SID": ACCOUNT, "TWILIO_AUTH_TOKEN": AUTH_TOKEN, "ADMIN_TOKEN": ADMIN}
    r, _ = await acceptance.run(BASE, env, "none/none", slow=False, quiet=True)
    bad = [(i, w, n) for i, w, s, n in r.rows if s == "FAIL"]
    check(not bad and r.count()["PASS"] >= 24, f"every automatic test case passes: {r.count()} {bad}")


async def talk_run():
    import talk
    env = {"TWILIO_ACCOUNT_SID": ACCOUNT, "TWILIO_AUTH_TOKEN": AUTH_TOKEN}
    text, _ = await talk.run(BASE, env, pause=0)
    rows = [x for x in text.splitlines() if x.startswith("| ") and not x.startswith("| Caller")]
    check(len(rows) >= 35 and "the call ended" not in text and "GAVE IN" not in text, f"the long conversations and the tricks run: {len(rows)} answers")


async def speed_run(http):
    print("\n[13] The answer starts while the caller is still talking")
    import acceptance
    import speed_check

    class Slow(ScriptedLLM):
        async def stream(self, *a, **k):
            await asyncio.sleep(0.9)                           # about what the real model needs
            async for chunk in super().stream(*a, **k):
                yield chunk
    before, app.state.llm = app.state.llm, Slow()
    p = acceptance.Phone(BASE, {"TWILIO_ACCOUNT_SID": ACCOUNT, "TWILIO_AUTH_TOKEN": AUTH_TOKEN}, http)
    plain, early = await speed_check.measure(p, speed_check.QUESTIONS[:4])
    print(speed_check.report(plain, early))
    import performance
    data = {"date": "x", "commit": "x", "pause_s": 0.5, "answers": await performance.first_words(p, 1, speed_check.QUESTIONS[:3]),
            "cuts": await performance.cutting_in(p, performance.CUTS[:2])}
    app.state.llm = before
    got = performance.summary(data)
    check(got["failed"] == 0 and got["asked"] == 8 and got["early"]["median"] < got["plain"]["median"]
          and got["old_words_max"] < 300, f"the performance report measures the same, and cutting in: {got}")
    check(min(plain) >= 850 and max(early) <= 700, f"the wait is shorter by the head start: {max(early):.0f} ms, not {min(plain):.0f}")


async def main():
    fake = FakeTwilio()
    app.state.llm, app.state.twilio = ScriptedLLM(), fake
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    try:
        async with httpx.AsyncClient(timeout=15) as http:
            check((await http.get(f"{BASE}/readyz")).status_code == 200, "server is up (/readyz)")
            await inbound(http)
            await owner_and_alert_call(http, fake)
            await price_alert_call(http, fake)
            await owner_pin_call(http)
            await briefing_and_dashboard(http, fake)
            await new_features(http, fake)
            await owner_extras(http, fake)
            await reach_more_people(http, fake)
            await judge_tour(http, fake)
            await checked_numbers_and_who_called(http, fake)
            texts, dials = len(fake.verify.sent), len(fake.calls.created)
            await acceptance_run(http)
            await talk_run()
            check((texts, dials) == (len(fake.verify.sent), len(fake.calls.created)),
                  "the acceptance run texts nobody and calls nobody")
            await speed_run(http)
    finally:
        server.should_exit = True
        await task
    failed = [w for ok, w in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    asyncio.run(main())
