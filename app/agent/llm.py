"""LLM adapters. The voice layer only depends on the `LLM` protocol, so tests can
plug in a fake model and run without network access."""
import logging
from dataclasses import dataclass
from typing import AsyncIterator, Protocol

from google import genai
from google.genai import errors, types

from app.config import get_settings

log = logging.getLogger("llm")


@dataclass
class Turn:
    role: str  # "user" or "assistant"
    text: str


class LLM(Protocol):
    def stream(self, system: str, history: list[Turn]) -> AsyncIterator[str]: ...


class GeminiLLM:
    """Streams text from Gemini. One client is created and reused for the whole process."""

    def __init__(self) -> None:
        s = get_settings()
        self._client = genai.Client(api_key=s.gemini_api_key)
        self._model = s.gemini_model
        self._disable_thinking = s.gemini_disable_thinking

    def _config(self, system: str, with_thinking_cfg: bool) -> types.GenerateContentConfig:
        kwargs = dict(system_instruction=system, max_output_tokens=220, temperature=0.4)
        if with_thinking_cfg:
            kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
        return types.GenerateContentConfig(**kwargs)

    async def _open(self, contents, system: str, thinking_off: bool):
        """Start a stream and pull the first chunk. Request errors (e.g. a model that
        rejects thinking_budget=0) can surface only once iteration starts, so we read
        one chunk here to catch them in one place."""
        stream = await self._client.aio.models.generate_content_stream(
            model=self._model, contents=contents, config=self._config(system, thinking_off))
        it = stream.__aiter__()
        try:
            first = await it.__anext__()
        except StopAsyncIteration:
            first = None
        return first, it

    @staticmethod
    def _texts(chunk):
        for cand in chunk.candidates or []:
            for part in (cand.content.parts if cand.content else None) or []:
                if part.text and not getattr(part, "thought", False):
                    yield part.text

    async def stream(self, system: str, history: list[Turn]) -> AsyncIterator[str]:
        contents = [
            types.Content(role="user" if t.role == "user" else "model", parts=[types.Part(text=t.text)])
            for t in history
        ]
        try:
            first, it = await self._open(contents, system, self._disable_thinking)
        except errors.ClientError as e:
            # Some models reject thinking_budget=0 with a 400. Retry once without it and
            # remember. Other errors (network, auth, quota) are raised unchanged.
            if not (self._disable_thinking and e.code == 400):
                raise
            log.warning("thinking config rejected, retrying without it: %s", str(e)[:200])
            self._disable_thinking = False
            first, it = await self._open(contents, system, False)
        if first is not None:
            for text in self._texts(first):
                yield text
        async for chunk in it:
            for text in self._texts(chunk):
                yield text
