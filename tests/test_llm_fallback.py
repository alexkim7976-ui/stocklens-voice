"""G7: when the primary Gemini model refuses the request (quota, outage), the call falls back
to a second model instead of apologizing. Written before the code."""
import asyncio
from types import SimpleNamespace as N

import pytest

from app.agent.llm import GeminiLLM, Turn
from app.config import Settings

ADMIN = {"Authorization": "Bearer " + "a" * 32}


def _text(t):
    return N(text=t, thought=False, function_call=None)


def _chunk(*parts):
    return N(candidates=[N(content=N(parts=list(parts)))])


class FakeStream:
    def __init__(self, chunks):
        self.chunks = chunks

    def __aiter__(self):
        async def gen():
            for c in self.chunks:
                yield c
        return gen()


def make_llm(create, fallback="fb"):
    llm = GeminiLLM.__new__(GeminiLLM)
    llm._client = N(aio=N(models=N(generate_content_stream=create)))
    llm._model, llm._disable_thinking, llm._tools = "m", False, None
    llm._fallback = fallback
    return llm


def run(llm):
    async def go():
        return [t async for t in llm.stream("sys", [Turn("user", "hi")])]
    return asyncio.run(go())


def test_primary_failure_switches_to_the_fallback_model():
    models = []

    async def create(model, contents, config):
        models.append(model)
        if model == "m":
            raise RuntimeError("quota")
        return FakeStream([_chunk(_text("Still here."))])
    assert "".join(run(make_llm(create))) == "Still here."
    assert models == ["m", "fb"]


def test_no_fallback_configured_raises_as_before():
    async def create(model, contents, config):
        raise RuntimeError("down")
    with pytest.raises(RuntimeError):
        run(make_llm(create, fallback=""))


def test_the_primary_is_used_when_healthy():
    models = []

    async def create(model, contents, config):
        models.append(model)
        return FakeStream([_chunk(_text("Hi."))])
    assert "".join(run(make_llm(create))) == "Hi." and models == ["m"]


def test_setting_exists_and_config_reports_it(client):
    assert Settings(public_base_url="https://x.test", twilio_account_sid="AC1", twilio_auth_token="t",
                    twilio_number="+12025550100", gemini_api_key="k", gemini_model="m",
                    gemini_fallback_model="f2", owner_phone="+12025550123", admin_token="a" * 32,
                    _env_file=None).gemini_fallback_model == "f2"
    body = client.get("/admin/config", headers=ADMIN).json()
    assert body["model_fallback"] is False                               # not set in tests
