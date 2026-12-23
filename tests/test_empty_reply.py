"""The model's hidden reasoning counts against the output limit, so a turn can end with
MAX_TOKENS before a single word is spoken (seen live on 2026-12-23, acceptance case B7).
The caller should get an answer, not an apology, and never silence. Written before the fix."""
import asyncio
from types import SimpleNamespace as N

from app.agent.llm import FILLER, GeminiLLM, Turn


def _text(t, thought=False):
    return N(text=t, thought=thought, function_call=None)


def _call(name):
    return N(text=None, thought=False, function_call=N(name=name, args={}, id="fc1"))


def _chunk(*parts, finish=None):
    return N(candidates=[N(content=N(parts=list(parts)), finish_reason=finish)])


EMPTY = [_chunk(finish="MAX_TOKENS")]


class FakeStream:
    def __init__(self, chunks):
        self.chunks = chunks

    def __aiter__(self):
        async def gen():
            for c in self.chunks:
                yield c
        return gen()


def run(scripted, fallback=""):
    """Returns what was spoken and the (model, output limit) of every request."""
    seen = []

    async def create(model, contents, config):
        seen.append((model, config.max_output_tokens))
        return FakeStream(scripted[len(seen) - 1])

    llm = GeminiLLM.__new__(GeminiLLM)
    llm._client = N(aio=N(models=N(generate_content_stream=create)))
    llm._model, llm._disable_thinking, llm._tools, llm._fallback = "m", False, None, fallback

    async def tool(name, args):
        return {"ok": True}

    async def go():
        return [t async for t in llm.stream("sys", [Turn("user", "Change it to 5 percent")], tool)]
    return asyncio.run(go()), seen


def test_the_output_limit_leaves_room_for_hidden_reasoning():
    _, seen = run([[_chunk(_text("Hi."))]])
    assert seen[0][1] >= 1000


def test_an_empty_reply_is_asked_again_once_with_more_room():
    out, seen = run([EMPTY, [_chunk(_text("Five percent. Should I save that?"))]])
    assert "".join(out) == "Five percent. Should I save that?"
    assert len(seen) == 2 and seen[1][1] > seen[0][1]


def test_reasoning_alone_is_not_an_answer():
    out, seen = run([[_chunk(_text("The caller wants...", thought=True), finish="MAX_TOKENS")],
                     [_chunk(_text("Done."))]])
    assert "".join(out) == "Done." and len(seen) == 2


def test_the_second_try_uses_the_fallback_model_when_there_is_one():
    _, seen = run([EMPTY, [_chunk(_text("Done."))]], fallback="fb")
    assert [m for m, _ in seen] == ["m", "fb"]


def test_it_gives_up_after_one_more_try():
    out, seen = run([EMPTY, EMPTY, EMPTY])
    assert out == [] and len(seen) == 2


def test_an_empty_reply_after_a_tool_is_asked_again_too():
    out, seen = run([[_chunk(_call("get_quote"))], EMPTY, [_chunk(_text("Nvidia is down."))]])
    assert out == [FILLER, "Nvidia is down."] and len(seen) == 3


def test_an_answer_that_has_started_is_never_asked_again():
    out, seen = run([[_chunk(_text("Nvidia is"), finish="MAX_TOKENS")]])
    assert out == ["Nvidia is"] and len(seen) == 1
