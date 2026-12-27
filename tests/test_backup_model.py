"""The backup model (2026-12-27). The slowest calls took nine seconds because one request hung, so a
second model now steps in. Changing models in the middle of a turn has a trap: Gemini signs its tool
calls, and another model may refuse them (400). Written before the change."""
import asyncio
from types import SimpleNamespace as N

import pytest
from google.genai import errors, types

from app.agent import llm as llm_mod
from app.agent.llm import GeminiLLM, Turn, least_thinking
from app.config import Settings

MAIN, BACKUP = "gemini-3.8-flash", "gemini-3.5-flash-lite"


def stream_of(*parts):
    class S:
        def __aiter__(self):
            async def gen():
                yield N(candidates=[N(content=N(parts=list(parts)), finish_reason="STOP")])
            return gen()
    return S()


def words(t):
    return stream_of(types.Part(text=t))


def call(name="get_quote", **args):
    return stream_of(types.Part(function_call=types.FunctionCall(name=name, args=args, id="1"),
                                thought_signature=b"signed by the first model"))


def ask(create, fallback=BACKUP, off=True):
    llm = GeminiLLM.__new__(GeminiLLM)
    llm._client = N(aio=N(models=N(generate_content_stream=create)))
    llm._model, llm._disable_thinking, llm._tools, llm._fallback = MAIN, off, None, fallback
    ran = []

    async def run_tool(name, args):
        ran.append(name)
        return {"price_usd": 123.4}

    async def go(q="hi"):
        return "".join([t async for t in llm.stream("sys", [Turn("user", q)], run_tool)])
    return llm, go, ran


def strict(contents, model):
    """A model that accepts only its own signatures, as Gemini 3 may."""
    for c in contents:
        for p in c.parts:
            if (p.function_call or p.function_response or p.thought_signature) and model != MAIN:
                raise errors.ClientError(400, {"error": {"message": "Thought signature is not valid"}})


@pytest.mark.parametrize("trouble", ["error", "hang"])
def test_the_backup_can_finish_a_turn_the_first_model_began(monkeypatch, trouble):
    monkeypatch.setattr(llm_mod, "HEDGE_AFTER_S", 0.05)
    monkeypatch.setattr(llm_mod, "HEDGE_WITH_BACKUP_S", 0.05)
    asked = []

    async def create(model, contents, config):
        asked.append((model, contents))
        strict(contents, model)
        if len(asked) == 1:
            return call(symbol="NVDA")
        if model == MAIN:
            if trouble == "hang":
                await asyncio.sleep(30)
            raise RuntimeError("overloaded")
        return words("It is at $123.40.")
    llm, go, ran = ask(create)
    assert asyncio.run(asyncio.wait_for(go(), 3)).endswith("It is at $123.40.")
    assert ran == ["get_quote"]                                       # looked up once, not again
    seen = " ".join(p.text or "" for c in asked[-1][1] for p in c.parts)
    assert "123.4" in seen and "get_quote" in seen and "hi" in seen    # the backup knows what was found
    roles = [c.role for c in asked[-1][1]]
    assert roles[0] == "user" and all(a != b for a, b in zip(roles, roles[1:]))


def test_the_first_model_keeps_its_own_signed_calls():
    asked = []

    async def create(model, contents, config):
        asked.append(contents)
        return call(symbol="NVDA") if len(asked) == 1 else words("Done.")
    _, go, _ = ask(create)
    asyncio.run(go())
    assert asked[1][1].parts[0].thought_signature == b"signed by the first model"


def test_a_refusal_about_something_else_does_not_slow_every_later_answer():
    """Any 400 used to switch the fast setting off for the whole server, until it restarted."""
    async def create(model, contents, config):
        raise errors.ClientError(400, {"error": {"message": "Thought signature is not valid"}})
    llm, go, _ = ask(create)
    with pytest.raises(errors.ClientError):
        asyncio.run(go())
    seen = []

    async def fine(model, contents, config):
        seen.append(config.thinking_config)
        return words("Hi.")
    llm._client = N(aio=N(models=N(generate_content_stream=fine)))
    asyncio.run(go())
    assert seen == [least_thinking(MAIN)]


def test_a_backup_that_dislikes_the_setting_does_not_change_it_for_the_first_model():
    seen, down = [], [True]

    async def create(model, contents, config):
        seen.append((model, config.thinking_config is not None))
        if model == MAIN and down[0]:
            raise RuntimeError("quota")
        if model == BACKUP and config.thinking_config is not None:
            raise errors.ClientError(400, {"error": {"message": "thinking level not supported"}})
        return words("Hi.")
    _, go, _ = ask(create)
    assert asyncio.run(go()) == "Hi."
    asyncio.run(go())
    assert seen[-1] == (BACKUP, False) and seen[-2] == (MAIN, True)    # remembered, for that model only
    down[0] = False
    asyncio.run(go())
    assert seen[-1] == (MAIN, True)


def test_the_lite_model_thinks_as_little_as_it_can():
    assert least_thinking(BACKUP).thinking_level == types.ThinkingLevel.MINIMAL
    assert least_thinking(MAIN).thinking_level == types.ThinkingLevel.LOW          # it has no minimal
    assert least_thinking("gemini-2.5-flash-lite").thinking_budget == 0


def test_a_second_model_is_asked_sooner_than_the_same_one_again():
    assert llm_mod.HEDGE_WITH_BACKUP_S < llm_mod.HEDGE_AFTER_S


def test_there_is_a_backup_unless_it_is_switched_off():
    base = dict(public_base_url="https://x.test", twilio_account_sid="AC1", twilio_auth_token="t",
                twilio_number="+12025550100", gemini_api_key="k", gemini_model=MAIN, owner_phone="+12025550123",
                admin_token="a" * 32, _env_file=None)
    import os
    saved = os.environ.pop("GEMINI_FALLBACK_MODEL", None)
    try:
        assert Settings(**base).gemini_fallback_model == BACKUP
        assert Settings(**base, gemini_fallback_model="").gemini_fallback_model == ""
    finally:
        if saved is not None:
            os.environ["GEMINI_FALLBACK_MODEL"] = saved
