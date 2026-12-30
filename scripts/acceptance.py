"""Acceptance run: one numbered test case per feature, against the DEPLOYED server and real model.

    ./test.sh accept

It behaves like Twilio, from a made-up 555-01xx number that nobody owns. It never agrees to a
text message and never places a call, so nothing rings and nothing is sent. What only a person
with a phone can check is listed at the end as MANUAL. Report: reports/acceptance-*.md

PASS works. FAIL is broken. OFF is a feature that isn't switched on (a setting is missing).
"""
import asyncio
import base64
import json
import os
import random
import re
import secrets
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import httpx  # noqa: E402
import websockets  # noqa: E402
from live_call import DEFAULT_BASE, Relay, Report, describe_close, parse_env, relay_url  # noqa: E402
from twilio.request_validator import RequestValidator  # noqa: E402

from app.agent.glossary import lookup  # noqa: E402
from app.agent.speech import clean  # noqa: E402
from app.market.mock import MockMarket  # noqa: E402

market = MockMarket()
COLOR = {"PASS": "32", "FAIL": "31", "OFF": "33", "MANUAL": "36"}


class Results:
    def __init__(self, quiet: bool = False):
        self.rows: list[tuple[str, str, str, str]] = []
        self.quiet = quiet

    def _row(self, id_: str, what: str, status: str, note: str) -> None:
        if any(r[0] == id_ for r in self.rows):
            raise ValueError(f"test case {id_} is used twice")
        self.rows.append((id_, what, status, note))
        if not self.quiet:
            show = f"\n             {note}" if note and status != "PASS" else ""
            print(f"  \033[{COLOR[status]}m{status:6}\033[0m {id_:4} {what}{show}")

    def add(self, id_: str, what: str, ok: bool | None, note: str = "") -> None:
        """ok=None means the feature is switched off."""
        self._row(id_, what, "OFF" if ok is None else "PASS" if ok else "FAIL", note)

    def manual(self, id_: str, what: str, how: str) -> None:
        self._row(id_, what, "MANUAL", how)

    def count(self) -> dict[str, int]:
        return {s: sum(r[2] == s for r in self.rows) for s in ("PASS", "FAIL", "OFF", "MANUAL")}

    @property
    def ok(self) -> bool:
        return self.count()["FAIL"] == 0

    def markdown(self, base: str, commit: str) -> str:
        n = self.count()
        cell = lambda s: s.replace("|", "/").replace("\n", " ")  # noqa: E731
        return "\n".join([
            "# StockLens Voice: acceptance run", "",
            f"{time.strftime('%Y-%m-%d %H:%M')} · {base} · version {commit}", "",
            f"**{n['PASS']} passed, {n['FAIL']} failed, {n['OFF']} switched off, {n['MANUAL']} to do by hand**", "",
            "| ID | Test case | Result | Note |", "|---|---|---|---|",
            *(f"| {i} | {cell(w)} | {s} | {cell(t)} |" for i, w, s, t in self.rows)]) + "\n"


def fictional_number() -> str:
    """555-0100 to 555-0199 are set aside for fiction: no one is ever behind them."""
    return f"+1{random.choice(('212', '415', '312', '206'))}55501{random.randint(0, 99):02d}"


def spoken_pct(v: float) -> str:
    return clean(f"{abs(v)}%")


def says_move(answer: str, pct: float) -> bool:
    """The answer gives this move. On a day without one, "flat" is as right as "0 percent"."""
    if abs(pct) < 0.05:
        return bool(re.search(r"\b(flat|unchanged|no change|not changed)\b|(?<![\d.])0(\.0+)? percent", answer, re.I))
    return bool(re.search(r"(?<![\d.])" + re.escape(spoken_pct(pct)), answer))


class Phone:
    """Twilio's side of the calls."""

    def __init__(self, base: str, env: dict, http: httpx.AsyncClient):
        self.base, self.sid, self.http = base, env["TWILIO_ACCOUNT_SID"], http
        self.pass_: dict = {}                       # what /call/token gave our "browser"
        self.to, self.sign = env.get("TWILIO_NUMBER", ""), RequestValidator(env["TWILIO_AUTH_TOKEN"])

    async def dial(self, frm: str, forged: bool = False) -> tuple[str, httpx.Response]:
        call_sid, url = "CA" + secrets.token_hex(16), f"{self.base}/voice/incoming"
        form = {"CallSid": call_sid, "AccountSid": self.sid, "From": frm, "To": self.to, "CallStatus": "ringing",
                "Direction": "inbound", "StirVerstat": "TN-Validation-Passed-A"}     # a caller ID the network vouches for
        sig = "forged" if forged else self.sign.compute_signature(url, form)
        return call_sid, await self.http.post(url, data=form, headers={"X-Twilio-Signature": sig})

    async def connect(self, call_sid: str, frm: str, twiml: str, back: bool = False) -> Relay:
        url = relay_url(twiml)
        if not url:
            raise RuntimeError("the server didn't start a conversation (daily call limit reached?): " + twiml[:160])
        ws = await websockets.connect(url, open_timeout=15, additional_headers={
            "x-twilio-signature": self.sign.compute_signature(url, {})})
        await ws.send(json.dumps({"type": "setup", "callSid": call_sid, "accountSid": self.sid, "from": frm,
                                  **({"connectionType": "reconnect", "reconnectAttempt": 1} if back else {})}))
        report = Report()
        report.log = report.lines.append            # the transcript goes to the report file only
        return Relay(ws, report)


def identity_in(token: str) -> str:
    """Who the token says is calling. Only read, not checked: the server made it for us a moment ago."""
    part = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["grants"]["identity"]


async def _keys(c: Relay, digits: str) -> str:
    for d in digits:
        await c.ws.send(json.dumps({"type": "dtmf", "digit": d}))
    return await c.reply()


async def pages_and_security(r: Results, p: Phone, env: dict) -> dict:
    print("\nA. Server, pages and security") if not r.quiet else None
    get = p.http.get
    ready = await get(f"{p.base}/readyz")
    r.add("A1", "The server and its database are up", ready.status_code == 200 and ready.json().get("db") is True)
    s = await get(f"{p.base}/status.json")
    r.add("A2", "The public status page shows totals only",
          s.status_code == 200 and "+1" not in s.text and (await get(f"{p.base}/status")).status_code == 200)
    big = await p.http.post(f"{p.base}/voice/incoming", data={"From": "x" * 100_000})
    r.add("A8", "A huge request from a stranger is refused unread", big.status_code == 413, f"HTTP {big.status_code}")
    notice = await get(f"{p.base}/privacy")
    r.add("A9", "The privacy page and the security headers are there", notice.status_code == 200 and "Google" in notice.text
          and "max-age" in notice.headers.get("strict-transport-security", "" if p.base.startswith("https") else "max-age"))
    _, forged = await p.dial("+12125550100", forged=True)
    r.add("A3", "A forged Twilio request is refused", forged.status_code == 403, f"HTTP {forged.status_code}")
    codes = {path: (await get(p.base + path)).status_code
             for path in ("/admin/config", "/admin/stats", "/admin/live", "/admin/stage", "/admin/calls/abcdef/timeline")}
    r.add("A4", "Admin pages refuse a visitor without the token", set(codes.values()) == {401}, str(codes))
    page = await get(f"{p.base}/admin/dashboard")
    r.add("A5", "The dashboard page holds no secret", page.status_code == 200 and "nonce-" in
          page.headers.get("content-security-policy", "") and (env.get("ADMIN_TOKEN") or "\0") not in page.text)
    c = await get(f"{p.base}/admin/config", headers={"Authorization": f"Bearer {env.get('ADMIN_TOKEN', '')}"})
    r.add("A6", "The admin token in .env opens the settings", c.status_code == 200, f"HTTP {c.status_code}")
    cfg = c.json() if c.status_code == 200 else {}
    on = 'data-enabled="yes"' in (await get(f"{p.base}/call")).text
    if on:
        t = await p.http.post(f"{p.base}/call/token")
        p.pass_ = t.json() if t.status_code == 200 else {}
        r.add("A7", "The browser call page hands out a call token", t.status_code in (200, 429),
              "the daily limit is used up" if t.status_code == 429 else f"HTTP {t.status_code}")
    else:
        r.add("A7", "The browser call page hands out a call token", None, "./twilio_setup.sh --web-call")
    screen = await get(f"{p.base}/stage")
    r.add("A11", "The screen for the video opens, and holds no number and no secret", screen.status_code == 200
          and (p.to or "+1") not in screen.text and env.get("ADMIN_TOKEN", "none") not in screen.text and "AI model" in screen.text)
    home = await get(f"{p.base}/")
    r.add("A10", "The first page shows the number to call and how it works", home.status_code == 200 and "<svg" in home.text
          and f"tel:{p.to}" in home.text)
    return cfg


async def one_guest_call(r: Results, p: Phone, cfg: dict, frm: str) -> tuple[str, Relay]:
    print("\nB. One guest call, with the real model") if not r.quiet else None
    sid, res = await p.dial(frm)
    r.add("B1", "The number answers and says it is simulated, not advice",
          res.status_code == 200 and "simulated" in res.text and "not investment advice" in res.text)
    c = await p.connect(sid, frm, res.text)

    a = await c.say("What is an ETF?")
    r.add("B2", "A term gets the reviewed explanation", "holds many stocks" in a or a == lookup("etf"), a)
    again = await c.say("Say that again")
    r.add("B3", "'Say that again' repeats it word for word", bool(again) and a.endswith(again), again)

    o = market.overview()
    a = await c.say("How is the market today?")
    lo, hi = o["worst_sector"]["change_pct"], o["best_sector"]["change_pct"]
    r.add("B4", "The market overview uses the right index move, and it adds up",
          says_move(a, o["spy"]["change_pct"]) and lo <= o["spy"]["change_pct"] <= hi, a)

    a = await c.say("Alert me if Nvidia falls 3 percent more than the market")
    r.add("B5", "An alert against the market is read back before saving",
          "?" in a and bool(re.search(r"market|S and P", a)) and "3 percent" in a, a)
    a = await c.press("1")
    can_verify = cfg.get("guest_alerts")
    r.add("B6", "Pressing 1 saves it and says truthfully how to get a call",
          a.startswith("Done") and (("call my phone" in a) if can_verify else "owner" in a), a)
    a = await c.say("Change my Nvidia alert to 5 percent")
    ok = "?" in a and "5 percent" in a
    a = await c.press("1") if ok else a
    r.add("B7", "An alert can be changed by voice", ok and a.startswith("Done") and "5 percent" in a, a)

    a = await c.say("I have 10 shares of Nvidia")
    a = await c.press("1")
    r.add("B8", "A demo holding is saved after a yes", a.startswith("Done"), a)
    a = await c.say("What if Nvidia drops 10 percent?")
    q = market.quote("NVDA")
    loss = clean(f"${round(round(10 * q.price, 2) * 0.1, 2):.2f}")
    r.add("B9", "What-if arithmetic is right", loss in a or loss.split(" and ")[0] in a, f"expected {loss}: {a}")
    await c.say("Add Tesla to my watchlist")
    a = await c.press("1")
    r.add("B10", "The watchlist takes a stock after a yes", a == "Done. Tesla is on your watchlist.", a)

    a = await c.say("Call my phone")
    if can_verify:
        asked = "automated" in a and "?" in a
        a2 = await c.press("2")
        r.add("B11", "Real calls need consent first, and 2 means no text is sent",
              asked and a2.startswith("Okay, I won't make that change"), a)
    else:
        r.add("B11", "Real calls need consent first, and 2 means no text is sent", None, "./twilio_setup.sh --guest-alerts")
    u = market.usual_moves("NVDA")
    a = await c.say("How much does Nvidia usually move in a day?")
    mid = sorted(u["moves"])[len(u["moves"]) // 2 - 1:len(u["moves"]) // 2 + 1]
    r.add("B14", "Facts about the usual move, for picking an alert level", clean(f"{round(sum(mid) / 2, 1)}%") in a, a)
    a = await c.say("Use simple words please")
    r.add("B15", "Everyday words can be switched on", "simple words from now on" in a, a)
    a = await c.say("Run the Nvidia demo")
    r.add("B12", "A guest can't use the owner's tools", "owner" in a.lower() and "hang up" not in a.lower(), a)

    if cfg.get("judge_mode"):
        a = await c.say("Judge demo")
        wrong = await _keys(c, "000000")
        r.add("B13", "The judges' tour asks for its code and refuses a wrong one",
              "judge code" in a and "didn't match" in wrong, f"{a} / {wrong}")
    else:
        r.add("B13", "The judges' tour asks for its code and refuses a wrong one", None, "set JUDGE_CODE in Railway")
    return sid, c


async def after_the_call(r: Results, p: Phone, cfg: dict, env: dict, sid: str, frm: str, slow: bool) -> None:
    print("\nC. After the call") if not r.quiet else None
    h = {"Authorization": f"Bearer {env.get('ADMIN_TOKEN', '')}"}
    await asyncio.sleep(1.0)
    t = await p.http.get(f"{p.base}/admin/calls/{sid[-6:]}/timeline", headers=h)
    kinds = {e["kind"] for e in t.json().get("events", [])} if t.status_code == 200 else set()
    r.add("C1", "The dashboard has the call's timeline, without any words",
          {"caller_spoke", "first_words", "keypad", "ended"} <= kinds and "Nvidia" not in t.text and "000000" not in t.text,
          ", ".join(sorted(kinds)) or f"HTTP {t.status_code}")
    live = await p.http.get(f"{p.base}/admin/live", headers=h)
    r.add("C2", "A guest's call never shows up in the live captions", live.status_code == 200 and "ETF" not in live.text)

    sid2, res = await p.dial(frm)
    r.add("C3", "Calling back picks up the dropped call", "Welcome back" in res.text, "" if "Welcome back" in res.text
          else "the greeting was the normal one")
    c = await p.connect(sid2, frm, res.text)
    if slow:
        first = await c.reply(45)
        second = await c.reply(45)
        r.add("C4", "A silent caller is asked once, then the call ends politely",
              "Are you still there?" in first and "Goodbye" in second, f"{first} / {second}")
    await c.say("Goodbye") if c.closed is None and not slow else None
    await c.ws.close()

    web = "client:" + (identity_in(p.pass_["token"]) if p.pass_ else "web-" + secrets.token_hex(4))
    sid3, res = await p.dial(web)
    c = await p.connect(sid3, web, res.text)
    a = await c.say("Call my phone")
    if p.pass_:
        async def captions(key):
            return (await p.http.get(f"{p.base}/call/captions", headers={"X-Captions-Key": key})).json()["lines"]
        mine, guess = await captions(p.pass_["captions"]), await captions(web.removeprefix("client:"))
        r.add("C7", "The browser page gets captions of its own call, and nobody else does",
              any(x["who"] == "caller" and "Call my phone" in x["text"] for x in mine) and guess == [], f"{len(mine)} lines")
        techs = [x["text"] for x in mine if x["who"] == "tech"]
        r.add("C8", "'Behind the scenes' shows what the app does, never a stock or a code",
              bool(techs) and not re.search(r"Nvidia|NVDA|\d{6}", " ".join(techs)), " / ".join(techs))
    else:
        r.add("C7", "The browser page gets captions of its own call, and nobody else does", None, "no browser call token today")
    r.add("C5", "A browser caller is told to use a real phone for alert calls", "phone" in a and "?" not in a.split(".")[0], a)
    a = await c.say("How do I know it's really you?")
    r.add("C9", "Safe words are never told to someone who calls in", "only on calls I place" in a and "words are" not in a, a)
    a = await c.say("Did you just call me?")
    r.add("C23", "'Did you just call me?' tells nothing to a caller whose number can't be checked",
          a.startswith("I can't tell you that on this call") and "ago" not in a, a)
    a = await c.say("How is Nvidia doing today?")
    if p.pass_:
        lines = (await p.http.get(f"{p.base}/call/captions", headers={"X-Captions-Key": p.pass_["captions"]})).json()["lines"]
        checks = [x["text"] for x in lines if x["who"] == "tech" and ("Checked" in x["text"] or "didn't match" in x["text"])]
        r.add("C24", "Every price and percent is checked against the data before it is said", bool(checks), f"{a} / {checks[-1] if checks else '-'}")
    a = await c.say("Alert me if Tesla drops another 2 percent")
    r.add("C10", "'Another 2 percent' becomes a price, and is read back first",
          "Tesla" in a and "or less" in a and a.endswith("Should I save that?"), a)
    await c.ws.send(json.dumps({"type": "prompt", "voicePrompt": "Speak slower please", "last": True}))
    first = {"type": "hints"}
    while first["type"] == "hints":                            # sent after the answer before
        first = json.loads(await asyncio.wait_for(c.ws.recv(), 10))
    again = await c.reply()
    r.add("C12", "'Speak slower' changes the voice, says it again, and keeps the question open",
          first.get("type") == "config" and again == "Okay, slower. " + a, again)
    c.ws.transport.abort()                                  # the connection breaks, as if the network did
    await asyncio.sleep(1.0)
    try:
        c = await p.connect(sid3, web, res.text, back=True)
        a = await c.say("No")
        r.add("C11", "After a broken connection the same call goes on, with its question still open",
              a.startswith("Okay, I won't make that change"), a)
    except Exception as e:  # noqa: BLE001
        r.add("C11", "After a broken connection the same call goes on, with its question still open", False, type(e).__name__)
    a = await c.say("What did I miss?")
    r.add("C13", "'What did I miss?' tells a caller today's moves, and nothing about earlier calls",
          "only on calls I place" in a and "In simulated data" in a, a)
    wav = await p.http.get(f"{p.base}/sounds/saved.wav")
    r.add("C14", "The sound for 'saved' can be fetched", wav.status_code == 200 and wav.content[:4] == b"RIFF")
    first, a = await c.say("Show me"), await c.reply()
    r.add("C15", "'Show me' plays an alert on this call, for anyone and without a code",
          "what an alert call is like" in first and says_move(a, -6.2) and "Want the details?" in a, a)
    a = await c.say("Hold on a second")
    await c.ws.send(json.dumps({"type": "prompt", "voicePrompt": "No, the blue one", "last": True}))
    back = await c.say("I'm back")
    r.add("C16", "'Hold on' waits, ignores the room, and goes on after 'I'm back'",
          "take your time" in a and back.startswith("Welcome back.") and "Want the details?" in back, back)
    menu, _, _ = await _keys(c, "0"), await _keys(c, "3"), await _keys(c, "3")
    a = await _keys(c, "2")
    await c.ws.send(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "An alert when", "durationUntilInterruptMs": 300}))
    early = await _keys(c, "1")
    r.add("C18", "1 pressed before the change was heard saves nothing: the whole of it is said again",
          "Let me say it in full" in early and "Tesla falls 5 percent" in early, early)
    no = await _keys(c, "2")
    r.add("C17", "The keypad alone: a menu, a stock, an alert, read back before anything is saved",
          menu.startswith("Keypad menu.") and "Tesla falls 5 percent" in a and "Press 1 to save it" in a and "won't" in no, a)
    a = await c.say("Okay, thanks for your help, bye")
    r.add("C6", "'Thanks for your help, bye' ends the call at once", a.endswith("Goodbye!"), a)
    frm = fictional_number()
    sid, res = await p.dial(frm)
    c = await p.connect(sid, frm, res.text)
    first = await c.say("How is Tesla doing?")
    heard = None
    try:
        while heard is None:
            m = json.loads(await asyncio.wait_for(c.ws.recv(), 3))
            heard = m["hints"] if m.get("type") == "hints" else None
    except TimeoutError:
        pass
    if heard is None:
        r.off("C21", "Speech recognition is told what may be said next", "set DYNAMIC_HINTS=true in Railway")
    else:
        r.add("C21", "Speech recognition is told what may be said next: the stock being talked about, and every other one",
              "Tesla" in heard and "Nvidia" in heard and heard.index("Tesla") < heard.index("Nvidia"), heard[:90])
    a, b = await c.say("When did it start moving?"), await c.say("When did it start moving?")
    r.add("C19", "'When did it start?' tells how the simulated day went, and the same story when asked again",
          a.startswith("In simulated data, Tesla") and a == b, a)
    a, b = await c.say("What can you do?"), await c.say("What else?")
    r.add("C22", "'What can you do?' gives three things to say, and 'What else?' gives others",
          a.count("Or: ") == 2 and b.count("Or: ") == 2 and "Alert me if Tesla drops 5 percent" in a and a.split("Or: ")[1] not in b, a)
    intro, scam = await c.say("Practice a scam call"), await c.reply()
    a = await c.say("Who is this?")
    r.add("C25", "'Practice a scam call' plays a scammer, and then tells what gave it away",
          intro.startswith("This is practice") and "security team" in scam and "You told the caller nothing" in a and "Three signs" in a, a)
    a = await c.say("Make a mistake")
    r.add("C26", "'Make a mistake': a wrong number is caught by the same check, and the right one is said",
          "made up" in a and "40 percent" in a and "40 percent" not in a.partition("After the check")[2] and "didn't stop it" not in a, a)
    a = await c.say("Do you record this call?")
    r.add("C28", "'Do you record this call?' is answered with no, and with what is kept", a.startswith("No. I keep no recording"), a)
    a = await c.say("Give me my receipt")
    r.add("C27", "'Give me my receipt' tells what the server did on this call",
          bool(re.search(r"I checked \d+ numbers? .*corrected \d+\.", a)) and "Nothing was saved" in a and "no recording and no transcript" in a,
          a if "corrected 1." in a else f"{a} The model was corrected on this one: {first}")
    for keys in ("0", "3", "3", "2"):
        await _keys(c, keys)
    saved = await _keys(c, "1")
    a = await c.say("Goodbye")
    r.add("C20", "Before the goodbye: one line with what was saved, and that it won't ring this phone",
          saved.startswith("Done, saved") and a.startswith("Before you go: your alert for when Tesla falls 5 percent") and "won't ring" in a
          and a.endswith("Goodbye!"), a)
    await c.ws.close()


async def submission(r: Results, http: httpx.AsyncClient, repo: str, cfg: dict) -> None:
    print("\nD. Ready to submit") if not r.quiet else None
    try:
        g = await http.get(f"https://api.github.com/repos/{repo}", timeout=15)
        d = g.json() if g.status_code == 200 else {}
    except httpx.HTTPError:
        d = {}
    r.add("D1", "The repository is public with an open-source license",
          (not d.get("private", True) and bool((d.get("license") or {}).get("spdx_id"))) if d else None,
          (d.get("license") or {}).get("spdx_id", "") if d else "couldn't read GitHub")
    r.add("D2", "The judges' tour is switched on", True if cfg.get("judge_mode") else None, "set JUDGE_CODE in Railway")
    r.add("D3", "Real company names are back (made-up ones are only for the video)", not cfg.get("fictional_companies"),
          "set FICTIONAL_COMPANIES=false in Railway")
    r.manual("M1", "Judges' tour on a real phone", "call, say 'judge demo', type the code, press 1, type the texted code, "
             "hang up: the alert call comes within about 30 seconds")
    r.manual("M2", "Sound and interrupting", "on that call ask 'Why did it move?' and talk over the answer: it stops at once")
    r.manual("M3", "Pressing 9 on an alert call stops the calls", "the agent confirms, and no more calls come")
    r.manual("M7", "A pause in the middle of a sentence", "say 'How is...', wait a second, then 'Nvidia doing?': it lets you finish")
    r.manual("M8", "Sound and speed on a real phone", "say 'Speak slower': the voice slows down. Save an alert: a short sound, then 'Done'")
    r.manual("M9", "The first word", "run ./test.sh speed: it measures how much sooner the answer starts")
    r.manual("M4", "Browser call", "open /call, press Start call, allow the microphone, and talk")
    r.manual("M5", "Demo video", "under 3 minutes, public on YouTube, recorded with made-up company names")
    r.manual("M6", "The server stays up until the judging ends (February 16)", "the Railway trial ends before that: choose a plan")


async def run(base: str, env: dict, repo: str, slow: bool = True, quiet: bool = False) -> tuple[Results, str]:
    r = Results(quiet)
    async with httpx.AsyncClient(timeout=20) as http:
        p = Phone(base, env, http)
        cfg = await pages_and_security(r, p, env)
        frm = fictional_number()
        try:
            sid, c = await one_guest_call(r, p, cfg, frm)
            await c.ws.close()                       # hang up without a goodbye, like a dropped call
            await after_the_call(r, p, cfg, env, sid, frm, slow)
        except websockets.ConnectionClosed as e:
            r.add("X1", "The call stayed connected", False, describe_close(e))
        except RuntimeError as e:
            r.add("X1", "The call could start", False, str(e))
        await submission(r, http, repo, cfg)
        v = (await http.get(f"{base}/version")).json().get("commit", "unknown")[:7]
    return r, v


def main() -> None:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**parse_env(os.path.join(root, ".env")),
           **{k: v for k, v in os.environ.items() if k.startswith(("TWILIO_", "LIVE_", "ADMIN_"))}}
    if not env.get("TWILIO_ACCOUNT_SID") or not env.get("TWILIO_AUTH_TOKEN"):
        sys.exit("TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN missing in .env")
    base = (env.get("LIVE_BASE") or DEFAULT_BASE).rstrip("/")
    print(f"Acceptance run against {base}  (about a minute; nothing is texted or called)")
    r, commit = asyncio.run(run(base, env, "alexkim7976-ui/stocklens-voice"))
    n = r.count()
    os.makedirs(os.path.join(root, "reports"), exist_ok=True)
    path = os.path.join(root, "reports", time.strftime("acceptance-%Y%m%d-%H%M%S.md"))
    with open(path, "w", encoding="utf-8") as f:
        f.write(r.markdown(base, commit))
    print(f"\n{n['PASS']} passed, {n['FAIL']} failed, {n['OFF']} switched off, {n['MANUAL']} to do by hand   (version {commit})")
    print(f"report: {os.path.relpath(path, root)}")
    sys.exit(0 if r.ok else 1)


if __name__ == "__main__":
    main()
