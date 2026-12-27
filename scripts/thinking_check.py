"""Which thinking setting suits a phone call? Asks your Gemini model the same questions with each one
and prints the time to the first words, the hidden reasoning used, and how often the reply was empty.
Then it tries the backup model: how fast it is, and whether it can finish an answer the first model began.

    ./test.sh thinking        (uses GEMINI_API_KEY and GEMINI_MODEL from .env; about 2 minutes)

Nothing is called or texted, and the key is never printed."""
import asyncio
import datetime
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

QUESTIONS = [
    "Change my Nvidia alert to 5 percent.",
    "How is Nvidia doing today?",
    "Tell me when Tesla falls 4 percent more than the market.",
    "What does volatility mean?",
]
REPEATS = 3


def settings(types) -> dict:
    t = types.ThinkingConfig
    return {"budget 0": t(thinking_budget=0), "level low (now)": t(thinking_level="LOW"), "model default": None}


def summary(rows: list[dict]) -> str:
    """rows: {"first": seconds or None, "thoughts": int, "empty": bool, "error": str}"""
    good = [r for r in rows if not r["error"]]
    if not good:
        return f"refused: {rows[0]['error']}"
    firsts = [r["first"] for r in good if r["first"] is not None]
    speed = f"first output p50 {statistics.median(firsts):.2f} s, slowest {max(firsts):.2f} s" if firsts else "no output"
    thoughts = [r["thoughts"] for r in good]
    text = (f"{speed}; hidden reasoning {statistics.median(thoughts):.0f} tokens, most {max(thoughts)}; "
            f"empty {sum(r['empty'] for r in good)} of {len(good)}")
    errors = len(rows) - len(good)
    return text + (f"; {errors} failed" if errors else "")


async def ask(client, types, model: str, question: str, thinking, system: str, tools) -> dict:
    row = {"first": None, "thoughts": 0, "empty": True, "error": ""}
    config = types.GenerateContentConfig(
        system_instruction=system, max_output_tokens=1024, temperature=0.4, thinking_config=thinking, tools=tools,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))
    t0 = time.perf_counter()
    try:
        async with asyncio.timeout(30):
            async for chunk in await client.aio.models.generate_content_stream(
                    model=model, contents=question, config=config):
                usage = chunk.usage_metadata
                row["thoughts"] = max(row["thoughts"], (usage and usage.thoughts_token_count) or 0)
                for cand in chunk.candidates or []:
                    for part in (cand.content.parts if cand.content else None) or []:
                        if part.function_call or (part.text and not part.thought):
                            row["first"] = row["first"] or time.perf_counter() - t0
                            row["empty"] = False
    except Exception as e:  # noqa: BLE001  one refused setting must not end the comparison
        row["error"] = f"{type(e).__name__} {getattr(e, 'code', '')} {getattr(e, 'message', '') or ''}".strip()[:160]
    return row


async def handover(client, types, model: str, backup: str) -> str:
    """The first model looks something up and then "fails"; the backup has to finish the answer."""
    from app.agent.llm import GeminiLLM, Turn
    from app.agent.tools import declarations
    real, asked = client.aio.models.generate_content_stream, []

    async def flaky(model, contents, config):
        asked.append(model)
        if model != backup and len(asked) > 1:
            raise RuntimeError("pretend outage")
        return await real(model=model, contents=contents, config=config)

    llm = GeminiLLM.__new__(GeminiLLM)
    models = type("Models", (), {"generate_content_stream": staticmethod(flaky)})()
    llm._client = type("Client", (), {"aio": type("Aio", (), {"models": models})()})()
    llm._model, llm._fallback, llm._disable_thinking = model, backup, True
    llm._tools = [types.Tool(function_declarations=[types.FunctionDeclaration(**d) for d in declarations()])]
    looked_up = []

    async def run_tool(name, args):
        looked_up.append(name)
        return {"symbol": "NVDA", "price_usd": 123.4, "change_pct_today": -6.2, "simulated": True}
    try:
        async with asyncio.timeout(30):
            said = "".join([t async for t in llm.stream(
                "You are on a phone call. Use get_quote for prices. Answer in one sentence.",
                [Turn("user", "What is the price of Nvidia right now?")], run_tool)])
    except Exception as e:  # noqa: BLE001
        return f"FAILED: {type(e).__name__} {str(e)[:160]}"
    if not looked_up or backup not in asked:
        return "not tried: the first model answered without looking anything up"
    return ("ok" if "123" in said else "WRONG ANSWER") + f": {said.strip()[:160]!r}"


async def main() -> int:
    from dotenv import dotenv_values
    from google import genai
    from google.genai import types

    from app.agent.llm import least_thinking
    from app.agent.prompt import SYSTEM_PROMPT
    from app.agent.tools import declarations
    from app.config import Settings
    env = {**dotenv_values(ROOT / ".env"), **os.environ}
    key, model = env.get("GEMINI_API_KEY"), env.get("GEMINI_MODEL")
    if not key or not model:
        print("GEMINI_API_KEY and GEMINI_MODEL must be in .env")
        return 1
    client = genai.Client(api_key=key)
    tools = [types.Tool(function_declarations=[types.FunctionDeclaration(**d) for d in declarations()])]
    configs = settings(types)
    rows: dict[str, list[dict]] = {name: [] for name in configs}
    print(f"{model}: {len(configs)} settings, {len(QUESTIONS) * REPEATS} questions each")
    for _ in range(REPEATS):                       # take turns, so a slow minute hits every setting
        for q in QUESTIONS:
            for name, thinking in configs.items():
                rows[name].append(await ask(client, types, model, q, thinking, SYSTEM_PROMPT, tools))
    lines = [f"{name:<16} {summary(r)}" for name, r in rows.items()]
    backup = env.get("GEMINI_FALLBACK_MODEL") or Settings.model_fields["gemini_fallback_model"].default
    if backup:
        found = [await ask(client, types, backup, q, least_thinking(backup), SYSTEM_PROMPT, tools)
                 for _ in range(REPEATS) for q in QUESTIONS]
        lines += [f"backup model     {backup}: {summary(found)}",
                  f"handover         {await handover(client, types, model, backup)}"]
    print("\n".join(lines))
    out = ROOT / "reports" / f"thinking-{datetime.datetime.now():%Y%m%d-%H%M%S}.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text(f"# Thinking settings on {model}\n\n" + "\n".join("- " + x for x in lines) + "\n")
    print(f"report: {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
