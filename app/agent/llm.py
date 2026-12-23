"""LLM adapters. The voice layer only depends on the `LLM` protocol, so tests can
plug in a fake model and run without network access."""
import asyncio
import logging
from dataclasses import dataclass
from typing import AsyncIterator, Awaitable, Callable, Protocol

from google import genai
from google.genai import errors, types

from app.config import get_settings

log = logging.getLogger("llm")


@dataclass
class Turn:
    role: str  # "user" or "assistant"
    text: str


class LLM(Protocol):
    def stream(self, system: str, history: list[Turn],
               run_tool: "ToolRunner | None" = None) -> AsyncIterator[str]: ...


ToolRunner = Callable[[str, dict], Awaitable[dict]]

MAX_TOOL_ROUNDS = 3
FILLER = "One sec. "
TOO_MANY_STEPS = "Sorry, that took too many steps. Could you ask that a simpler way?"


class GeminiLLM:
    """Streams text from Gemini and runs tool calls in a bounded loop.

    Within one caller turn, the model's own parts (including thought signatures)
    are sent back unchanged when we return tool results, as the API requires.
    Across turns we keep plain text only, which keeps prompts short."""

    def __init__(self, tool_declarations: list[dict] | None = None) -> None:
        s = get_settings()
        self._client = genai.Client(api_key=s.gemini_api_key)
        self._model = s.gemini_model
        self._fallback = s.gemini_fallback_model
        self._disable_thinking = s.gemini_disable_thinking
        self._tools = [types.Tool(function_declarations=[types.FunctionDeclaration(**d) for d in tool_declarations])] \
            if tool_declarations else None

    def _config(self, system: str, thinking_off: bool, with_tools: bool) -> types.GenerateContentConfig:
        kwargs = dict(system_instruction=system, max_output_tokens=220, temperature=0.4)
        if thinking_off:
            kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
        if with_tools and self._tools:
            kwargs["tools"] = self._tools
            kwargs["automatic_function_calling"] = types.AutomaticFunctionCallingConfig(disable=True)
        return types.GenerateContentConfig(**kwargs)

    async def _open(self, contents, system: str, thinking_off: bool, with_tools: bool, model: str | None = None):
        """Start a stream and pull the first chunk. Request errors (e.g. a model that
        rejects thinking_budget=0) can surface only once iteration starts."""
        stream = await self._client.aio.models.generate_content_stream(
            model=model or self._model, contents=contents, config=self._config(system, thinking_off, with_tools))
        it = stream.__aiter__()
        try:
            first = await it.__anext__()
        except StopAsyncIteration:
            first = None
        return first, it

    async def _open_with_retry(self, contents, system, with_tools, model: str | None = None):
        try:
            return await self._open(contents, system, self._disable_thinking, with_tools, model)
        except errors.ClientError as e:
            # Some models reject thinking_budget=0 with a 400. Retry once without it and
            # remember. Other errors (network, auth, quota) are raised unchanged.
            if not (self._disable_thinking and e.code == 400):
                raise
            log.warning("thinking config rejected, retrying without it: %s", str(e)[:200])
            self._disable_thinking = False
            return await self._open(contents, system, False, with_tools, model)

    async def _open_with_fallback(self, contents, system, with_tools, model: str):
        """One extra safety net: if the chosen model can't even start (quota, outage), start
        the reply on the fallback model instead, so the call keeps going."""
        try:
            return model, await self._open_with_retry(contents, system, with_tools, model)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            fallback = getattr(self, "_fallback", "")
            if not fallback or model == fallback:
                raise
            log.warning("model %s failed (%s); falling back to %s", model, str(e)[:160], fallback)
            return fallback, await self._open_with_retry(contents, system, with_tools, fallback)

    async def warm(self, system: str) -> None:
        """One tiny request while the greeting plays, so the caller's first question doesn't
        also pay for opening the connection to the model. Best effort: never raises."""
        try:
            config = self._config(system, self._disable_thinking, True)
            config.max_output_tokens = 1
            await self._client.aio.models.generate_content(model=self._model, contents="Hi", config=config)
        except Exception as e:  # noqa: BLE001
            log.info("warm-up skipped: %s", str(e)[:200])

    async def stream(self, system: str, history: list[Turn],
                     run_tool: ToolRunner | None = None) -> AsyncIterator[str]:
        contents = [
            types.Content(role="user" if t.role == "user" else "model", parts=[types.Part(text=t.text)])
            for t in history
        ]
        said_filler = False
        model = self._model
        for _ in range(MAX_TOOL_ROUNDS + 1):
            model, (first, it) = await self._open_with_fallback(contents, system, run_tool is not None, model)
            model_parts, calls = [], []

            async def chunks():
                if first is not None:
                    yield first
                async for c in it:
                    yield c

            finish = None
            async for chunk in chunks():
                for cand in chunk.candidates or []:
                    finish = getattr(cand, "finish_reason", None) or finish
                    for part in (cand.content.parts if cand.content else None) or []:
                        model_parts.append(part)          # keep everything, incl. signatures
                        if part.function_call:
                            calls.append(part.function_call)
                        elif part.text and not getattr(part, "thought", False):
                            yield part.text
            if not calls or run_tool is None:
                if not any(getattr(pp, "text", None) for pp in model_parts):
                    log.warning("empty model reply finish=%s", finish)
                return
            if not said_filler:
                said_filler = True
                yield FILLER
            contents.append(types.Content(role="model", parts=model_parts))
            results = await asyncio.gather(*(run_tool(c.name, dict(c.args or {})) for c in calls))
            log.info("tools %s", [c.name for c in calls])
            contents.append(types.Content(role="user", parts=[
                types.Part.from_function_response(name=c.name, response=r, id=c.id)
                for c, r in zip(calls, results)]))
        yield TOO_MANY_STEPS
