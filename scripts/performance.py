"""Measure the DEPLOYED server and write the numbers, with a chart, into README.md.

    ./test.sh report

What is measured, always from outside, by a program that talks to the server the way Twilio does:
- first words: from the caller's last word to the first word of the answer, with and without an early start
  (app/voice/draft.py), each question both ways;
- cutting in: how long words of the old answer still arrive after the caller has cut in, and how soon the new question
  is answered;
- failures: questions that got no answer, an apology, or a broken connection.
Not in it: Twilio's own speech recognition and voice, which add time on a real call. Every single value goes to
docs/performance.json, slow and failed ones too, so the numbers can be checked. About 5 minutes and 60 model requests;
nobody is called.
"""
import asyncio
import datetime
import html
import json
import os
import statistics
import subprocess
import sys
import time

import httpx

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import speed_check  # noqa: E402
from acceptance import Phone, fictional_number  # noqa: E402
from live_call import DEFAULT_BASE, parse_env  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
START, END = "<!-- performance:start -->", "<!-- performance:end -->"
ROUNDS, TIMEOUT_S, LISTEN_S = 2, 25.0, 1.5
APOLOGY = "having trouble"
CUTS = (("Compare Nvidia and AMD for me", "Wait, how is Apple doing", "Apple"), ("Why did Tesla move today", "Sorry, how is Meta doing", "Meta"),
        ("How did Amazon do this week", "Actually, how is Netflix doing", "Netflix"), ("Any headlines about Microsoft", "Hold that, how is AMD doing", "AMD"))


async def _until_last(ws, t0: float, want: str = "") -> tuple[float | None, str]:
    """(milliseconds to the first real word, all the words) of one answer; None if nothing came."""
    first, said, end = None, "", time.perf_counter() + TIMEOUT_S
    while (left := end - time.perf_counter()) > 0:
        try:
            m = json.loads(await asyncio.wait_for(ws.recv(), left))
        except TimeoutError:
            break
        if m.get("type") != "text":
            continue
        if first is None and m["token"].strip() and m["token"] not in speed_check.NUDGES:
            first = (time.perf_counter() - t0) * 1000
        said += m["token"]
        if m.get("last"):
            if not want or want in said:
                return first, said
            first, said = None, ""                             # the end of the old answer
    return None, said


async def ask(ws, question: str, early: bool) -> dict:
    if early:
        words = question.split()
        for n in range(3, len(words) + 1):
            await ws.send(json.dumps({"type": "prompt", "voicePrompt": " ".join(words[:n]), "last": False}))
            await asyncio.sleep(0.12)
    await asyncio.sleep(speed_check.PAUSE_S)
    t0 = time.perf_counter()
    await ws.send(json.dumps({"type": "prompt", "voicePrompt": question + "?", "last": True}))
    ms, said = await _until_last(ws, t0)
    ok = ms is not None and APOLOGY not in said
    return {"early": early, "ms": round(ms) if ok else None, "ok": ok}


async def first_words(p: Phone, rounds: int = ROUNDS, questions=speed_check.QUESTIONS) -> list[dict]:
    out = []
    for r in range(rounds * 2):                                # every question both ways, in alternating order
        out += await _on_a_call(p, [(q, (i % 2 == 0) != bool(r % 2)) for i, q in enumerate(questions)])
    return out


async def _on_a_call(p: Phone, plan: list[tuple[str, bool]]) -> list[dict]:
    done: list[dict] = []
    try:
        frm = fictional_number()
        sid, res = await p.dial(frm)
        c = await p.connect(sid, frm, res.text)
        for q, early in plan:
            done.append(await ask(c.ws, q, early))
        await c.ws.close()
    except Exception as e:  # noqa: BLE001 - a broken call is a result, not a reason to stop
        print(f"  a call broke off: {type(e).__name__}")
        done += [{"early": early, "ms": None, "ok": False} for _, early in plan[len(done):]]
    return done


async def cutting_in(p: Phone, cuts=CUTS) -> list[dict]:
    """The caller talks over an answer the moment it starts."""
    out = []
    frm = fictional_number()
    sid, res = await p.dial(frm)
    c = await p.connect(sid, frm, res.text)
    for first, then, about in cuts:
        try:
            await c.ws.send(json.dumps({"type": "prompt", "voicePrompt": first + "?", "last": True}))
            while True:
                m = json.loads(await asyncio.wait_for(c.ws.recv(), TIMEOUT_S))
                if m.get("type") == "text" and m["token"].strip() and m["token"] not in speed_check.NUDGES:
                    break
            t0, old = time.perf_counter(), 0.0
            await c.ws.send(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": m["token"], "durationUntilInterruptMs": 200}))
            while (left := LISTEN_S - (time.perf_counter() - t0)) > 0:
                try:
                    m = json.loads(await asyncio.wait_for(c.ws.recv(), left))
                except TimeoutError:
                    break
                if m.get("type") == "text" and m["token"].strip():
                    old = (time.perf_counter() - t0) * 1000
            t1 = time.perf_counter()
            await c.ws.send(json.dumps({"type": "prompt", "voicePrompt": then + "?", "last": True}))
            ms, said = await _until_last(c.ws, t1, about)
            ok = ms is not None and APOLOGY not in said
            out.append({"old_words_ms": round(old), "ms": round(ms) if ok else None, "ok": ok})
        except Exception as e:  # noqa: BLE001
            print(f"  cutting in failed: {type(e).__name__}")
            out.append({"old_words_ms": None, "ms": None, "ok": False})
            break
    out += [{"old_words_ms": None, "ms": None, "ok": False}] * (len(cuts) - len(out))
    await c.ws.close()
    return out


def _p95(xs: list[float]) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(0.95 * (len(xs) - 1)))]


def summary(data: dict) -> dict:
    """Only counted and sorted, nothing left out: an answer that never came is a failure, not a missing value."""
    def group(early: bool) -> dict:
        xs = [a["ms"] for a in data["answers"] if a["early"] is early and a["ok"]]
        return {"n": len(xs), "median": statistics.median(xs) if xs else None, "p95": _p95(xs) if xs else None}
    every = [*data["answers"], *data["cuts"]]
    old = [c["old_words_ms"] for c in data["cuts"] if c["old_words_ms"] is not None]
    new = [c["ms"] for c in data["cuts"] if c["ok"]]
    return {"plain": group(False), "early": group(True), "asked": len(every), "failed": sum(not a["ok"] for a in every),
            "cuts": len(data["cuts"]), "old_words_max": max(old) if old else None, "new_median": statistics.median(new) if new else None}


def _s(ms: float | None) -> str:
    return "–" if ms is None else f"{ms / 1000:.2f} s"


INK = {"light": ("#ffffff", "#191919", "#666666", "#e4e4e4", "#257de0", "#f47230"),
       "dark": ("#191919", "#efefef", "#9c9c9c", "#383838", "#338ced", "#e76624")}
W, H, LEFT, RIGHT, ROWS = 760, 232, 190, 24, (78, 148)


def chart(data: dict, mode: str) -> str:
    """Every measured answer as a dot, and the median of each group as a line with its value."""
    surface, ink, soft, grid, early_c, plain_c = INK[mode]
    s, answers = summary(data), [a for a in data["answers"] if a["ok"]]
    top = max([a["ms"] for a in answers] + [1000]) / 1000
    step = next(x for x in (0.5, 1, 2, 5, 10) if top / x <= 7)
    end = step * -(-top // step)

    def x(ms: float) -> float:
        return round(LEFT + (W - LEFT - RIGHT) * ms / 1000 / end, 1)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" '
           f'font-family="system-ui, -apple-system, Segoe UI, sans-serif" font-size="14"><title>{html.escape(alt(data))}</title>',
           f'<rect width="{W}" height="{H}" rx="8" fill="{surface}"/>',
           f'<text x="20" y="30" fill="{ink}" font-size="16" font-weight="600">Time to the first word of the answer</text>']
    for i in range(round(end / step) + 1):
        v = i * step
        out.append(f'<line x1="{x(v * 1000)}" x2="{x(v * 1000)}" y1="48" y2="182" stroke="{grid}"/>'
                   f'<text x="{x(v * 1000)}" y="202" fill="{soft}" font-size="12" text-anchor="middle">{v:g}</text>')
    out.append(f'<text x="{W - RIGHT}" y="222" fill="{soft}" font-size="12" text-anchor="end">seconds after the caller\'s last word</text>')
    for y, early, name, note, color in ((ROWS[0], True, "Early start", "answer begun while talking", early_c),
                                        (ROWS[1], False, "Without it", "answer begun afterwards", plain_c)):
        g = s["early" if early else "plain"]
        out.append(f'<text x="20" y="{y}" fill="{ink}" font-weight="600">{name}</text><text x="20" y="{y + 17}" fill="{soft}" font-size="12">{note}</text>')
        mine = [a["ms"] for a in answers if a["early"] is early]
        for n, ms in enumerate(mine):                          # a little up and down, so that equal values don't hide each other
            out.append(f'<circle cx="{x(ms)}" cy="{y + 4 + (-9, 0, 9)[n % 3]}" r="4.5" fill="{color}" stroke="{surface}" stroke-width="1.5"/>')
        if g["median"] is not None:
            mx = x(g["median"])
            side = 'x="{}" text-anchor="end"'.format(mx - 6) if mx > W - 150 else f'x="{mx + 6}"'
            out.append(f'<line x1="{mx}" x2="{mx}" y1="{y - 24}" y2="{y + 22}" stroke="{ink}" stroke-width="2"/>'
                       f'<text {side} y="{y - 14}" fill="{ink}" font-size="13" font-weight="600">median {_s(g["median"])}</text>')
    return "\n".join(out) + "\n</svg>\n"


def alt(data: dict) -> str:
    s = summary(data)
    return (f"First word of the answer: median {_s(s['early']['median'])} with an early start, {_s(s['plain']['median'])} without it, "
            f"{s['early']['n']} and {s['plain']['n']} answers")


def section(data: dict) -> str:
    s = summary(data)
    gain = ""
    if s["plain"]["median"] is not None and s["early"]["median"] is not None:
        d = s["plain"]["median"] - s["early"]["median"]
        gain = (f"The answer starts **{d / 1000:.2f} s sooner** when it is begun while the caller is still talking." if d >= 50 else
                "Beginning the answer while the caller is still talking made no clear difference in this run.")
    old = s["old_words_max"]
    return f"""{START}
Measured on {data['date']} at the deployed server (version `{data['commit']}`) by a program that talks to it the way Twilio does.
{gain}

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/performance-dark.svg">
  <img alt="{html.escape(alt(data))}" src="docs/performance-light.svg" width="760">
</picture>

| | Median | 95th percentile | Answers |
|---|---|---|---|
| First word, with an early start | {_s(s['early']['median'])} | {_s(s['early']['p95'])} | {s['early']['n']} |
| First word, without it | {_s(s['plain']['median'])} | {_s(s['plain']['p95'])} | {s['plain']['n']} |
| First word after cutting in with a new question | {_s(s['new_median'])} | | {s['cuts']} |

- **Cutting in:** {'no word of the old answer arrived' if old == 0 else f'the last word of the old answer arrived within {old} ms' if old is not None else 'not measured'} after the caller had cut in ({s['cuts']} tries).
- **Failures:** {s['failed']} of {s['asked']} questions got no proper answer (none, an apology, or a broken connection).

Not included: Twilio's speech recognition and voice, which add time on a real call, and the {data['pause_s']:g} s pause after the last word, which is
ours. Every value, slow ones too, is in [docs/performance.json](docs/performance.json). `./test.sh report` measures again.
{END}"""


def write(data: dict, root: str = ROOT) -> None:
    os.makedirs(os.path.join(root, "docs"), exist_ok=True)
    for name, text in (("performance.json", json.dumps(data, indent=1) + "\n"), ("performance-light.svg", chart(data, "light")),
                       ("performance-dark.svg", chart(data, "dark"))):
        with open(os.path.join(root, "docs", name), "w", encoding="utf-8") as f:
            f.write(text)
    path = os.path.join(root, "README.md")
    with open(path, encoding="utf-8") as f:
        readme = f.read()
    a, b = readme.index(START), readme.index(END) + len(END)
    with open(path, "w", encoding="utf-8") as f:
        f.write(readme[:a] + section(data) + readme[b:])


async def measure(p: Phone, commit: str, rounds: int = ROUNDS) -> dict:
    return {"date": datetime.datetime.now(datetime.UTC).date().isoformat(), "commit": commit, "pause_s": speed_check.PAUSE_S,
            "answers": await first_words(p, rounds), "cuts": await cutting_in(p)}


async def main() -> None:
    env = {**parse_env(os.path.join(ROOT, ".env")), **{k: v for k, v in os.environ.items() if k.startswith(("TWILIO_", "LIVE_"))}}
    if not env.get("TWILIO_ACCOUNT_SID") or not env.get("TWILIO_AUTH_TOKEN"):
        sys.exit("TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN missing in .env")
    base = (env.get("LIVE_BASE") or DEFAULT_BASE).rstrip("/")
    print(f"Measuring {base}  (about 5 minutes)")
    async with httpx.AsyncClient(timeout=20) as http:
        commit = (await http.get(f"{base}/status.json")).json().get("commit") or subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=ROOT).stdout.strip()  # noqa: S607
        data = await measure(Phone(base, env, http), str(commit)[:7])
    s = summary(data)
    if not s["plain"]["n"] or not s["early"]["n"]:
        sys.exit("No answers came, so nothing was written. Run ./test.sh accept to see what is wrong.")
    write(data)
    print(f"  first word, early start   median {_s(s['early']['median'])}\n  first word, without it    median {_s(s['plain']['median'])}\n"
          f"  after cutting in          median {_s(s['new_median'])}, old words for at most {s['old_words_max']} ms\n"
          f"  failures                  {s['failed']} of {s['asked']}\nWritten to README.md and docs/. To publish it: commit and push.")


if __name__ == "__main__":
    asyncio.run(main())
