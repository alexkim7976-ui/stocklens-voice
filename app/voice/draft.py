"""An answer that is started while the caller is still talking. It is only a guess: it is used if the final words
turn out to be the same, and thrown away if not. Until then it may read, never change anything."""
import asyncio
import re
import time
from collections.abc import AsyncIterator


def same_words(text: str) -> str:
    """Partial words come without the final ones' capitals and punctuation."""
    t = re.sub(r"[^\w%$. ']", " ", (text or "").lower().replace("’", "'"))
    return " ".join(w.strip(".'") for w in t.split() if w.strip(".'"))


class Draft:
    def __init__(self, words: str, state: tuple):
        self.words, self.state, self.started = words, state, time.monotonic()
        self.chunks: asyncio.Queue = asyncio.Queue()
        self.adopted = asyncio.Event()             # the caller really said this: now it is the answer
        self.run_tool = None                       # the real turn's tools, once adopted
        self.used_tool = self.backup = False
        self.task: asyncio.Task | None = None

    def begin(self, answer: AsyncIterator[str]) -> None:
        async def write() -> None:
            try:
                async for chunk in answer:
                    self.chunks.put_nowait((chunk, None))
                self.chunks.put_nowait((None, None))
            except Exception as e:  # noqa: BLE001 - told to whoever reads it, if anyone does
                self.chunks.put_nowait((None, e))
        self.task = asyncio.create_task(write())

    def adopt(self, run_tool) -> int:
        self.run_tool = run_tool
        self.adopted.set()
        return round((time.monotonic() - self.started) * 1000)

    async def read(self) -> AsyncIterator[str]:
        while True:
            chunk, error = await self.chunks.get()
            if error is not None:
                raise error
            if chunk is None:
                return
            yield chunk

    def drop(self) -> None:
        if self.task is not None:
            self.task.cancel()
