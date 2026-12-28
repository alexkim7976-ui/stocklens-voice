"""How much faster is the first word when the answer starts while the caller still talks (EARLY_ANSWER)?

Asks the DEPLOYED server the same questions in two ways, taking turns: only the final words, and the way Twilio
sends them (the words while they are spoken, then the final ones after a pause). Both are timed from the final
words to the first word of the answer. The pause is ours, so the gain on a real call depends on how long Twilio
waits before it calls a sentence finished. Two calls, about 25 model requests, nobody is called.

    ./test.sh speed
"""
import asyncio
import json
import os
import statistics
import sys
import time

import httpx

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from acceptance import Phone, fictional_number  # noqa: E402
from live_call import DEFAULT_BASE, parse_env  # noqa: E402

PAUSE_S = 0.5
QUESTIONS = ("How is Nvidia doing today", "Why did Tesla move today", "Compare Apple and Microsoft for me", "How is the market doing today",
             "Any headlines about Amazon", "How did Meta do this week", "Is AMD up or down today", "Tell me about Netflix today")
NUDGES = ("One moment. ", "Still checking. ", "One sec. ")


async def first_word_ms(ws, question: str, early: bool) -> float:
    if early:
        words = question.split()
        for n in range(3, len(words) + 1):                     # the words as they are spoken
            await ws.send(json.dumps({"type": "prompt", "voicePrompt": " ".join(words[:n]), "last": False}))
            await asyncio.sleep(0.12)
    await asyncio.sleep(PAUSE_S)
    t, ms = time.perf_counter(), None
    await ws.send(json.dumps({"type": "prompt", "voicePrompt": question + "?", "last": True}))
    while True:
        m = json.loads(await asyncio.wait_for(ws.recv(), 25))
        if m.get("type") != "text":
            continue
        if ms is None and m["token"].strip() and m["token"] not in NUDGES:
            ms = (time.perf_counter() - t) * 1000
        if m.get("last"):
            return ms if ms is not None else 25_000.0


async def measure(p: Phone, questions=QUESTIONS) -> tuple[list[float], list[float]]:
    plain, early = [], []
    for flip in (False, True):                                 # each question both ways, in the opposite order
        frm = fictional_number()
        sid, res = await p.dial(frm)
        c = await p.connect(sid, frm, res.text)
        for i, q in enumerate(questions):
            is_early = (i % 2 == 0) != flip
            (early if is_early else plain).append(await first_word_ms(c.ws, q, is_early))
        await c.ws.close()
    return plain, early


def report(plain: list[float], early: list[float]) -> str:
    a, b = statistics.median(plain), statistics.median(early)
    return (f"  only the final words    median {a / 1000:.2f} s   (fastest {min(plain) / 1000:.2f}, slowest {max(plain) / 1000:.2f})\n"
            f"  started while talking   median {b / 1000:.2f} s   (fastest {min(early) / 1000:.2f}, slowest {max(early) / 1000:.2f})\n"
            f"  difference              {(a - b) / 1000:+.2f} s, with a pause of {PAUSE_S} s before the final words")


async def main() -> None:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**parse_env(os.path.join(root, ".env")), **{k: v for k, v in os.environ.items() if k.startswith(("TWILIO_", "LIVE_"))}}
    if not env.get("TWILIO_ACCOUNT_SID") or not env.get("TWILIO_AUTH_TOKEN"):
        sys.exit("TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN missing in .env")
    base = (env.get("LIVE_BASE") or DEFAULT_BASE).rstrip("/")
    print(f"First words, measured at {base}  (about a minute)")
    async with httpx.AsyncClient(timeout=20) as http:
        print(report(*await measure(Phone(base, env, http))))


if __name__ == "__main__":
    asyncio.run(main())
