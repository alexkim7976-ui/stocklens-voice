"""Check your Gemini key and model, and measure time to first token.

    GEMINI_API_KEY=... GEMINI_MODEL=... python scripts/gemini_smoke.py
"""
import asyncio
import os
import sys
import time
from pathlib import Path

from google import genai
from google.genai import errors, types

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.agent.llm import least_thinking  # noqa: E402


async def main():
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    model = os.environ["GEMINI_MODEL"]
    for i in range(3):
        t0 = time.perf_counter()
        first = None
        out = ""
        cfg = types.GenerateContentConfig(max_output_tokens=120,
                                          thinking_config=least_thinking(model))
        prompt = "In one sentence, what does a stock market index measure?"
        try:
            async for chunk in await client.aio.models.generate_content_stream(
                    model=model, contents=prompt, config=cfg):
                if chunk.text:
                    first = first or (time.perf_counter() - t0) * 1000
                    out += chunk.text
        except errors.ClientError as e:
            if e.code != 400:
                raise
            print("thinking setting rejected, retrying without it")
            t0 = time.perf_counter()
            async for chunk in await client.aio.models.generate_content_stream(model=model, contents=prompt):
                if chunk.text:
                    first = first or (time.perf_counter() - t0) * 1000
                    out += chunk.text
        print(f"run {i + 1}: first token {first:.0f} ms, total {(time.perf_counter() - t0) * 1000:.0f} ms")
    print("Reply:", out.strip())


asyncio.run(main())
