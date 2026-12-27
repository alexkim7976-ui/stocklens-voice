"""Many people call at the same moment. Does anyone wait longer, get someone else's answer, or get dropped?

    ./test.sh load            30 calls at once, 4 questions each (about 20 s, no keys, no phone, no cost)
    ./test.sh load 60

Real: the server, signatures, WebSockets, database and speech filter, in this computer. Pretend: Twilio,
and a model that always takes 0.4 s to start. So the extra time over 0.4 s is the server's own."""
import asyncio
import os
import re
import secrets
import statistics
import sys
import time

os.environ.update({"INBOUND_GLOBAL_PER_DAY": "100000", "INBOUND_PER_CALLER_PER_DAY": "1000", "INBOUND_MINUTES_PER_DAY": "100000",
                   "LOG_LEVEL": "ERROR"})
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e2e_fake_phone as fake  # noqa: E402

import httpx  # noqa: E402
import uvicorn  # noqa: E402

MODEL_S, QUESTIONS, STOCKS = 0.4, 4, ["Nvidia", "Apple", "Microsoft", "Tesla", "Netflix", "Amazon", "Meta", "AMD"]
MAX_EXTRA_P95_S = 0.5


class SteadyModel:
    """Repeats the caller's own secret word, so an answer that went to the wrong call shows."""

    async def stream(self, system, history, run_tool=None):
        await asyncio.sleep(MODEL_S)
        word = re.search(r"code word (\w+)", history[-1].text)
        for piece in ("In simulated ", "data, ", word[1] if word else "nothing", " is up."):
            yield piece
            await asyncio.sleep(0.01)


async def one_caller(http, n: int, start: asyncio.Event) -> dict:
    out = {"times": [], "wrong": 0, "error": ""}
    try:
        sid, frm = "CA" + secrets.token_hex(16), f"+1212555{n % 10_000:04d}"
        await fake.post_signed(http, "/voice/incoming", {"CallSid": sid, "AccountSid": fake.ACCOUNT, "From": frm})
        c = await fake.Relay.open(sid, "inbound", frm=frm)
        await start.wait()
        for q in range(QUESTIONS):
            word = f"w{n}q{q}"
            t0 = time.perf_counter()
            answer = await c.say(f"How is {STOCKS[(n + q) % len(STOCKS)]}? The code word {word}", timeout=20)
            out["times"].append(time.perf_counter() - t0)
            out["wrong"] += word not in answer.replace(" ", "")
        await c.close()
    except Exception as e:  # noqa: BLE001 - one dropped call must be counted, not end the test
        out["error"] = f"{type(e).__name__}: {e}"[:120]
    return out


async def crowd(http, n: int, first: int) -> dict:
    start = asyncio.Event()
    callers = [asyncio.create_task(one_caller(http, first + i, start)) for i in range(n)]
    await asyncio.sleep(1.0 + n * 0.02)
    start.set()
    rows = await asyncio.gather(*callers)
    times = sorted(t for r in rows for t in r["times"])
    return {"calls": n, "answers": len(times), "p50": statistics.median(times) if times else None,
            "p95": times[int(0.95 * (len(times) - 1))] if times else None, "slowest": times[-1] if times else None,
            "wrong": sum(r["wrong"] for r in rows), "dropped": [r["error"] for r in rows if r["error"]]}


def verdict(alone: dict, together: dict) -> list[str]:
    """What is wrong, in words. Empty = passed."""
    bad = []
    if together["dropped"]:
        bad.append(f"{len(together['dropped'])} calls dropped ({together['dropped'][0]})")
    if together["wrong"]:
        bad.append(f"{together['wrong']} answers went to the wrong caller")
    if together["answers"] != together["calls"] * QUESTIONS:
        bad.append(f"{together['answers']} answers instead of {together['calls'] * QUESTIONS}")
    if together["p95"] is not None and together["p95"] - alone["p50"] > MAX_EXTRA_P95_S:
        bad.append(f"slow answers take {together['p95'] - alone['p50']:.2f} s longer in a crowd (limit {MAX_EXTRA_P95_S} s)")
    return bad


async def main() -> int:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    fake.app.state.llm, fake.app.state.twilio = SteadyModel(), fake.FakeTwilio()
    server = uvicorn.Server(uvicorn.Config(fake.app, host="127.0.0.1", port=fake.PORT, log_level="error"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    try:
        async with httpx.AsyncClient(timeout=30) as http:
            alone, together = await crowd(http, 1, 0), await crowd(http, n, 100)
    finally:
        server.should_exit = True
        await task
    for r in (alone, together):
        if r["p50"] is not None:
            print(f"{r['calls']:>4} at once: whole answer p50 {r['p50']:.2f} s, p95 {r['p95']:.2f} s, slowest {r['slowest']:.2f} s; "
                  f"{r['wrong']} mixed up, {len(r['dropped'])} dropped")
    bad = verdict(alone, together)
    print("PASS  nobody waits, is dropped or hears someone else's answer" if not bad else "FAIL  " + "; ".join(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
