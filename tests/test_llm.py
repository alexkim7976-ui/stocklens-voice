"""GeminiLLM tool loop against a fake client (no network)."""
import asyncio
from types import SimpleNamespace as N

from app.agent.llm import FILLER, GeminiLLM, Turn


def _chunk(*parts):
    return N(candidates=[N(content=N(parts=list(parts)))])


def _text(t):
    return N(text=t, thought=False, function_call=None)


def _call(name, args, cid="fc1"):
    return N(text=None, thought=False, function_call=N(name=name, args=args, id=cid), thought_signature=b"sig")


class FakeStream:
    def __init__(self, chunks):
        self.chunks = chunks

    def __aiter__(self):
        async def gen():
            for c in self.chunks:
                yield c
        return gen()


def test_tool_loop_runs_tool_and_preserves_parts():
    scripted = [
        [_chunk(_call("get_quote", {"symbol": "NVDA"}))],
        [_chunk(_text("Nvidia is down six point two percent, "), _text("simulated data."))],
    ]
    seen = []

    async def create(model, contents, config):
        seen.append(list(contents))
        return FakeStream(scripted[len(seen) - 1])

    llm = GeminiLLM.__new__(GeminiLLM)
    llm._client = N(aio=N(models=N(generate_content_stream=create)))
    llm._model, llm._disable_thinking, llm._tools = "m", False, ["tool"]
    calls = []

    async def run_tool(name, args):
        calls.append((name, args))
        return {"symbol": "NVDA", "change_pct_today": -6.2}

    async def go():
        return [t async for t in llm.stream("sys", [Turn("user", "How is Nvidia?")], run_tool)]

    out = asyncio.run(go())
    assert out[0] == FILLER
    assert "".join(out[1:]) == "Nvidia is down six point two percent, simulated data."
    assert calls == [("get_quote", {"symbol": "NVDA"})]
    second = seen[1]
    model_turn, tool_turn = second[-2], second[-1]
    assert model_turn.role == "model"
    assert model_turn.parts[0].function_call.name == "get_quote"   # original part kept (signature)
    assert tool_turn.parts[0].function_response.id == "fc1"


def test_tool_loop_is_bounded():
    async def create(model, contents, config):
        return FakeStream([_chunk(_call("get_quote", {"symbol": "NVDA"}))])

    llm = GeminiLLM.__new__(GeminiLLM)
    llm._client = N(aio=N(models=N(generate_content_stream=create)))
    llm._model, llm._disable_thinking, llm._tools = "m", False, ["tool"]

    async def run_tool(name, args):
        return {}

    async def go():
        return [t async for t in llm.stream("sys", [Turn("user", "x")], run_tool)]

    out = asyncio.run(go())
    assert out[-1].startswith("Sorry, that took too many steps")
