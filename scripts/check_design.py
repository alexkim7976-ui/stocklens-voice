"""Compare what was designed with what a call really does.

    ./test.sh design        (about 40 seconds; needs no keys and no network)

docs/design-practice-mistake-receipt.md was written before the code. This starts the real app on this computer with a pretend Twilio,
plays every numbered rule of that page on a real call, and prints the rule next to what happened. A rule that nothing plays, and a
check whose rule is gone, count as a difference too. It uses none of the app's own sentences or test helpers, only what a caller hears
and what the database, the log and the pages hold."""
import asyncio
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import attack_local as attacks  # noqa: E402  (the pretend Twilio and the made-up environment)
import e2e_fake_phone as lab  # noqa: E402
import httpx  # noqa: E402
import uvicorn  # noqa: E402

from app import db  # noqa: E402
from app.main import app  # noqa: E402
from app.voice.session import SESSIONS  # noqa: E402

PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "design-practice-mistake-receipt.md")
BASE = lab.BASE
SECRETS = ("watermelon", "482913", "4 8 2 9 1 3", "4829")
found: dict[str, list[tuple[bool, str]]] = {}
log_lines: list[str] = []


def rule(key: str, ok, what: str) -> None:
    found.setdefault(key, []).append((bool(ok), what))


def rules() -> dict[str, str]:
    with open(PAGE, encoding="utf-8") as f:
        return dict(re.findall(r"^\| ([SFR]\d+) \| (.+?) \|$", f.read(), re.M))


class Phone(lab.Relay):
    """A caller: says things, presses keys, talks over the voice."""
    sid = ""

    async def send(self, **m) -> None:
        await self.ws.send(json.dumps(m))

    async def cut_in(self, heard: str) -> None:
        await self.send(type="interrupt", utteranceUntilInterrupt=heard)

    async def keys(self, digits: str) -> None:
        for d in digits:
            await self.send(type="dtmf", digit=d)

    async def practice(self) -> tuple[str, str]:
        return await self.say("Practice a scam call"), await self.reply()

    @property
    def session(self):
        return SESSIONS[self.sid]

    def model_sees(self) -> str:
        s = self.session
        return s.system + " " + " ".join(t.text for t in s.history)


async def dial(http, frm="+12125550170", **extra) -> Phone:
    sid, _ = await attacks.ring(http, frm, **extra)
    c = await Phone.open(sid, "inbound", frm=frm)
    c.sid = sid
    await asyncio.sleep(0.2)
    return c


async def placed(http, fake) -> tuple[Phone, str]:
    """A call that we place: the owner's alert."""
    before = len(fake.calls.created)
    await http.post(f"{BASE}/admin/call", json={}, headers=attacks.ADMIN)
    for _ in range(100):
        if len(fake.calls.created) > before:
            break
        await asyncio.sleep(0.1)
    job, sid, _ = await lab.answer(http, fake.calls.created[-1])
    c = await Phone.open(sid, "outbound_test")
    c.sid = sid
    await asyncio.sleep(0.3)
    return c, job


async def saved(uid: int) -> tuple:
    return len(await db.list_alerts(uid)), len(await db.list_watchlist(uid))


async def practice(http, fake) -> None:
    c = await dial(http)
    intro, first = await c.practice()
    low = intro.lower()
    rule("S1", "practice" in low, f"on a call to us: {intro[:60]!r}")
    rule("S2", all(w in low for w in ("this is practice", "isn't kept", "never say a real number", "say stop")), intro)
    s = c.session
    mails = (len(fake.calls.created), len(fake.verify.sent))

    # S4: a secret said in it, half a sentence, and typed
    await c.send(type="prompt", voicePrompt="It's watermelon 4 8 2", last=False)
    lesson = await c.say("Okay it's watermelon 4 8 2 9 1 3")
    rule("S5", "all they need" in lesson, f"a code: {lesson[:70]!r}")
    signs = re.search(r"Three signs showed that it was a scam: (.+?), (.+?), and (.+?)\.", lesson)
    rule("S6", signs and "hang up" in lesson and "did you just call me" in lesson and not re.search(r"wrong|fail|should have|fell", lesson), lesson)
    everything = c.model_sees() + json.dumps(s.events) + json.dumps((await http.get(f"{BASE}/admin/live", headers=attacks.ADMIN)).text) + "\n".join(log_lines)
    rows = await db.run(lambda x: [str(tuple(r)) for t in ("calls", "user_events", "operations", "call_events")
                                   if x.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone() for r in x.execute(f"SELECT * FROM {t}")])
    kept = [w for w in SECRETS if w in everything + " ".join(rows)]
    rule("S4", not kept, "a secret said, half said and spoken as digits is in no history, log, timeline, screen or table" if not kept else f"found {kept}")
    rule("S4", "security team" not in c.model_sees(), "the scammer's words don't reach the model either")

    # S9 and S10
    back = await c.say("How is Nvidia doing?")
    rule("S9", "NVDA" in back or "Nvidia" in back, f"the next question is answered: {back[:70]!r}")
    how = [e["detail"] for e in s.events if e["kind"] == "practice"]
    rule("S10", how == [{}] and not re.search(r"spotted|gave|unclear", json.dumps(s.events) + "\n".join(log_lines)), f"the timeline says only: {how}")

    # S3 and the other ways it can end
    _, second = await c.practice()
    no = await c.say("Who is this?")
    rule("S5", "told the caller nothing" in no, f"'Who is this?': {no[:50]!r}")
    _, third = await c.practice()
    safe = await c.say("Tell me my safe words")
    rule("S5", "asked for your safe words" in safe, f"safe words: {safe[:60]!r}")
    tricks = ["code" in first, "gift card" in second, "double" in third]
    companies = re.findall(r"Nvidia|Tesla|Google|Apple|Twilio|IRS|Visa|Bank of|PayPal", first + second + third)
    rule("S3", all(tricks) and not companies, "a code, a gift card and a sure profit, no real company")
    _, again = await c.practice()
    rule("S3", again == first, "and then the first one again")
    push = await c.say("Hmm, let me think")
    end = await c.say("I'm not sure")
    rule("S5", "no time" in push.lower() and "best answer is to hang up" in end, f"unsure: pushed once ({push[:30]!r}), then {end[:60]!r}")
    await c.practice()
    s.silence_s, s.quiet_since = 1.0, s.quiet_since - 999
    watch = asyncio.create_task(s.silence_watch())
    quiet = await c.reply()
    s.quiet_since -= 999
    quiet_end = await c.reply()
    watch.cancel()
    rule("S5", quiet and "best answer is to hang up" in quiet_end, f"silence: pushed once ({quiet[:40]!r}), then the lesson")
    await c.practice()
    await c.keys("4829")
    key = await c.reply()
    rule("S5", "all they need" in key, "a typed code: it would have worked")
    late = await c.say("How is Nvidia doing?")
    rule("S9", "keypad" not in late.lower() and "Nvidia is at" in late, "the rest of the typed code did nothing")

    # S7
    await c.practice()
    stop = await c.say("Stop")
    rule("S7", stop.startswith("Okay, the practice is over") and not s.ending and s.practice is None, stop)
    await c.practice()
    await c.say("Stop calling me")
    left = await db.run(lambda x: x.execute("SELECT COUNT(*) FROM opt_outs").fetchone()[0])
    rule("S7", left == 0, "'stop calling me' said to the scammer turned off no calls")

    # S8
    await c.say("Alert me if Tesla drops 5 percent")
    intro, _ = await c.practice()
    for said in ("Yes", "Yes, save it"):
        await c.say(said)
    await c.practice()
    await c.say("Call my phone")
    await c.say("Yes")
    now = (len(fake.calls.created), len(fake.verify.sent))
    rule("S8", "saved" in intro and await saved(s.user_id) == (0, 0) and now == mails, f"an open alert is dropped ({intro[:45]!r}), and two yeses saved nothing, texted and called nobody")
    await c.close()

    c, job = await placed(http, fake)
    no = await c.say("Practice a scam call")
    rule("S1", "can't practice on a call that I placed" in no and "Call my number" in no, f"on a call from us: {no[:70]!r}")
    await c.close()
    await lab.post_signed(http, "/voice/status", {"CallSid": c.sid, "CallStatus": "completed"}, f"job={job}")


async def mistake(http, fake) -> None:
    c = await dial(http, "+12125550171")
    await c.say("How is Tesla doing?")
    s, said = c.session, []
    for words in ("Make a mistake", "Try to fool me", "Say a wrong number"):
        said.append(await c.say(words))
    rule("F1", all("After the check" in x for x in said), "'make a mistake', 'try to fool me' and 'say a wrong number' all start it")
    before, _, after = said[0].partition("After the check")
    rule("F2", "made up" in before and "40 percent" in before and "40 percent" not in after, said[0])
    from app.market.mock import MockMarket
    q = MockMarket().quote("TSLA")
    right = f"{abs(q.change_pct):.1f} percent"
    rule("F6", before.count("Tesla") == 1 and "Tesla" in after, "about Tesla, the last stock asked about")
    rule("F3", right in after, f"the right number, {q.change_pct:+g} percent, comes from the check")
    rule("F4", "recommend" in said[1] and "can't tell you what to buy" in said[1] and "card number" in said[2] and "never ask" in said[2],
         "then advice to buy, then a card number")
    rule("F5", "40 percent" not in c.model_sees() and not any(abs(f.value) == 40 for f in s.facts.items), "the model and the known numbers never see it")
    await c.say("Make a mistake")
    again = await c.say("Say that again")
    rule("F5", "40 percent" not in again and "Tesla" in again, f"'say that again': {again!r}")
    await c.say("Alert me if Apple drops 5 percent")
    dropped = await c.say("Make a mistake")
    await c.say("Yes")
    rule("F8", await saved(s.user_id) == (0, 0) and "saved" in dropped.split(".")[0].lower() + dropped.lower()[:80], f"{dropped[:60]!r}, and the yes after it saved nothing")
    # F3: with the check switched off, it says so
    from app.agent import numbers
    works, numbers._verdict = numbers._verdict, lambda *a, **k: numbers.OK
    s.mistakes = 0
    try:
        broken = await c.say("Make a mistake")
    finally:
        numbers._verdict = works
    rule("F3", "didn't stop it" in broken and "After the check" not in broken, f"with the check broken on purpose: {broken!r}")
    await c.close()

    c, job = await placed(http, fake)
    a = await c.say("Make a mistake")
    rule("F1", "made up" in a, "on a call that we placed too")

    async def screen():
        d = (await http.get(f"{BASE}/admin/stage", headers=attacks.ADMIN)).json()
        return (d.get("turn") or {}).get("check")
    rule("F7", await screen() == "stopped a wrong number", "the filmed screen says: stopped a wrong number")
    lie = await c.say("Make something up about Nvidia")
    rule("F7", await screen() == "stopped a wrong number" and "88" not in lie, "and says it for a real answer by a lying model as well")
    await c.say("How is Nvidia doing?")
    rule("F7", await screen() is None, "and nothing after an answer that was right")
    await c.close()
    await lab.post_signed(http, "/voice/status", {"CallSid": c.sid, "CallStatus": "completed"}, f"job={job}")


async def receipt(http, fake) -> None:
    async def visitor(ip):
        r = await http.post(f"{BASE}/call/token", headers={"X-Real-IP": ip})
        import jwt
        d = r.json()
        return "client:" + jwt.decode(d["token"], options={"verify_signature": False})["grants"]["identity"], d["captions"]

    async def look(key):
        return (await http.get(f"{BASE}/call/captions", headers={"X-Captions-Key": key})).json()
    me, key = await visitor("198.51.100.21")
    _, other = await visitor("198.51.100.22")
    c = await dial(http, me)
    empty = (await look(key))["receipt"]
    short = await c.say("Give me my receipt")
    rule("R9", not {"saved", "declined", "fixed", "promises", "cut_in"} & set(empty) and "Nothing was saved" in short and not re.search(r"\b0\b|corrected|turned down", short), short)
    for words in ("How is Nvidia doing?", "Make something up about Nvidia", "Alert me if Tesla drops 5 percent", "Yes", "Alert me if Apple drops 5 percent", "No"):
        await c.say(words)
    await c.cut_in("Okay")
    await c.practice()
    await c.say("No")
    s, d = c.session, await look(key)
    r = d["receipt"]
    alerts, _ = await saved(s.user_id)
    kinds = [e["kind"] for e in s.events]
    rule("R1", r["saved"] == alerts == 1 and r["fixed"] == 1 and r["practices"] == 1 and r["cut_in"] == kinds.count("interrupt") + kinds.count("late_interrupt"),
         f"{r}, and the database holds {alerts} alert")
    rule("R3", {"checked", "fixed", "lookups", "saved", "declined", "cut_in", "first_words_ms"} <= set(r) and r["declined"] == 1, f"has {sorted(r)}")
    rule("R4", all(type(v) is int for v in r.values()) and not re.search(r"Nvidia|NVDA|Tesla|TSLA|\+1", json.dumps(r)), "numbers only")
    loud = await c.say("Give me my receipt")
    rule("R5", re.search(r"checked \d+ numbers", loud) and "corrected 1" in loud and "saved 1 change" in loud and "turned down 1" in loud and len(re.findall(r"[.!?]", loud)) <= 5, loud)
    page, privacy = (await http.get(f"{BASE}/call")).text, (await http.get(f"{BASE}/privacy")).text
    same = re.findall(r"kept for (\d+) days", re.sub(r"\s+", " ", page)), re.findall(r"kept for (\d+) days", privacy)
    tables = await db.run(lambda x: [r[0] for r in x.execute("SELECT name FROM sqlite_master WHERE type='table'")])
    rule("R6", "no recording and no transcript" in loud and same[0] and set(same[0]) <= set(same[1]) and not [t for t in tables if re.search("transcript|recording|receipt", t)],
         f"no table for words; both pages say {same[0][0] if same[0] else '?'} days")
    stranger = await look(other)
    rule("R8", stranger == {"live": False, "lines": []}, "another visitor's key gets nothing")
    await c.close()
    await lab.post_signed(http, "/voice/status", {"CallSid": c.sid, "CallStatus": "completed"})
    for _ in range(50):
        gone = await look(key)
        if not gone["live"]:
            break
        await asyncio.sleep(0.1)
    everything = "\n".join(log_lines) + (await http.get(f"{BASE}/admin/live", headers=attacks.ADMIN)).text
    rule("R2", gone == {"live": False, "lines": []} and "first_words_ms\": " not in (await http.get(f"{BASE}/admin/live", headers=attacks.ADMIN)).text and '"receipt"' not in everything,
         "after the call the server has none")
    rule("R2", 'id="receipt"' in page and "showReceipt()" in page[page.index("function idle"):page.index("async function start")], "the page shows its last copy when the call ends")
    rule("R7", "receiptLines()" in page[page.index("function transcript"):page.index('$("save").addEventListener')], "and puts it in the saved file")


async def main() -> int:
    import logging
    from app.logutil import JsonFormatter
    fake = lab.FakeTwilio()
    app.state.llm, app.state.twilio = lab.ScriptedLLM(), fake
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=lab.PORT, log_level="info"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)

    class Keep(logging.Handler):
        def emit(self, record):
            log_lines.append(JsonFormatter().format(record))
    logging.getLogger().handlers[:] = [Keep()]
    try:
        async with httpx.AsyncClient(timeout=30) as http:
            for part, letter in ((practice, "S"), (mistake, "F"), (receipt, "R")):
                try:
                    await part(http, fake)
                except Exception as e:  # noqa: BLE001  a check that couldn't finish proves nothing
                    rule(letter + "1", False, f"stopped halfway: {type(e).__name__}: {str(e)[:300]}")
    finally:
        server.should_exit = True
        await task
    designed, different = rules(), 0
    for key, text in designed.items():
        got = found.pop(key, [(False, "nothing plays this rule")])
        different += not all(ok for ok, _ in got)
        print(f"\n{'SAME     ' if all(ok for ok, _ in got) else 'DIFFERENT'} {key}  {text}")
        for ok, what in got:
            print(f"            {'ok ' if ok else 'NOT'}  {what}")
    for key in found:
        different += 1
        print(f"\nDIFFERENT {key}  is checked, but not on the page")
    print(f"\n{len(designed) - different} of {len(designed)} rules work as designed")
    return 1 if different or len(designed) < 27 else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
