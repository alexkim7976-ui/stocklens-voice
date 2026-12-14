"""Check your Gemini key and model, and measure time to first token.

    GEMINI_API_KEY=... GEMINI_MODEL=... python scripts/gemini_smoke.py
"""
import asyncio
import os
import time

from google import genai
from google.genai import types


async def main():
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    model = os.environ["GEMINI_MODEL"]
    for i in range(3):
        t0 = time.perf_counter()
        first = None
        out = ""
        cfg = types.GenerateContentConfig(max_output_tokens=120,
                                          thinking_config=types.ThinkingConfig(thinking_budget=0))
        try:
            stream = await client.aio.models.generate_content_stream(
                model=model, contents="In one sentence, what does a stock market index measure?", config=cfg)
        except Exception as e:
            print("thinking_budget=0 rejected, retrying without it:", str(e)[:120])
            stream = await client.aio.models.generate_content_stream(
                model=model, contents="In one sentence, what does a stock market index measure?")
        async for chunk in stream:
            if chunk.text:
                first = first or (time.perf_counter() - t0) * 1000
                out += chunk.text
        print(f"run {i + 1}: first token {first:.0f} ms, total {(time.perf_counter() - t0) * 1000:.0f} ms")
    print("Reply:", out.strip())


asyncio.run(main())
