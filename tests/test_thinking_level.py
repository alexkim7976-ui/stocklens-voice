"""Gemini 3 replaced the thinking budget with a level. Measured on gemini-3.8-flash on 2026-12-25 (12
questions each): level low started in 1.91 s (median), budget 0 in 2.48 s, with less hidden
reasoning. Older models only know the budget. Written before the change."""
import asyncio
from types import SimpleNamespace as N

import pytest
from google.genai import errors, types

from app.agent.llm import GeminiLLM, Turn


class FakeStream:
    def __aiter__(self):
        async def gen():
            yield N(candidates=[N(content=N(parts=[N(text="Hi.", thought=False, function_call=None)]),
                                  finish_reason="STOP")])
        return gen()


def make(model, create=None, generate=None, fallback="", off=True):
    llm = GeminiLLM.__new__(GeminiLLM)
    llm._client = N(aio=N(models=N(generate_content_stream=create, generate_content=generate)))
    llm._model, llm._disable_thinking, llm._tools, llm._fallback = model, off, None, fallback
    return llm


def talk(llm):
    async def go():
        return "".join([t async for t in llm.stream("sys", [Turn("user", "hi")])])
    return asyncio.run(go())


def sent(model, **kw):
    seen = []

    async def create(model, contents, config):
        seen.append(config.thinking_config)
        return FakeStream()
    talk(make(model, create, **kw))
    return seen[0]


@pytest.mark.parametrize("model", ["gemini-3.8-flash", "models/gemini-3.6-flash", "gemini-4-argon", "gemini-flash-latest"])
def test_current_models_get_the_low_level(model):
    t = sent(model)
    assert t.thinking_level == types.ThinkingLevel.LOW and t.thinking_budget is None


@pytest.mark.parametrize("model", ["gemini-2.5-flash", "models/gemini-2.5-flash-lite", "gemini-2.0-flash"])
def test_older_models_keep_the_budget(model):
    t = sent(model)
    assert t.thinking_budget == 0 and t.thinking_level is None


def test_the_setting_can_still_be_left_to_the_model():
    assert sent("gemini-3.8-flash", off=False) is None


def test_the_fallback_model_gets_its_own_kind_of_setting():
    seen = []

    async def create(model, contents, config):
        seen.append((model, config.thinking_config))
        if len(seen) == 1:
            raise RuntimeError("quota")
        return FakeStream()
    assert talk(make("gemini-3.8-flash", create, fallback="gemini-2.5-flash")) == "Hi."
    assert seen[0][1].thinking_level == types.ThinkingLevel.LOW
    assert seen[1][0] == "gemini-2.5-flash" and seen[1][1].thinking_budget == 0


def test_a_model_that_refuses_the_setting_is_asked_without_it():
    seen = []

    async def create(model, contents, config):
        seen.append(config.thinking_config)
        if config.thinking_config is not None:
            raise errors.ClientError(400, {"error": {"message": "thinking level not supported"}})
        return FakeStream()
    assert talk(make("gemini-3.8-flash", create)) == "Hi." and seen[-1] is None and len(seen) == 2


def test_the_warm_up_sends_the_same_setting():
    seen = []

    async def generate(model, contents, config):
        seen.append(config.thinking_config)
    asyncio.run(make("gemini-3.8-flash", generate=generate).warm("sys"))
    assert seen[0].thinking_level == types.ThinkingLevel.LOW
