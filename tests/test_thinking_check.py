"""The thinking comparison reports honestly: refused settings, empty replies and slow ones all show."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from thinking_check import handover, summary  # noqa: E402


def row(first=1.0, thoughts=0, empty=False, error=""):
    return {"first": first, "thoughts": thoughts, "empty": empty, "error": error}


def test_speed_reasoning_and_empty_replies_are_counted():
    s = summary([row(1.0, 50), row(2.0, 250), row(None, 1024, empty=True)])
    assert "p50 1.50 s, slowest 2.00 s" in s and "most 1024" in s and "empty 1 of 3" in s


def test_a_refused_setting_says_so():
    assert summary([row(None, error="ClientError 400")] * 2) == "refused: ClientError 400"


def test_a_partial_failure_is_not_hidden():
    assert summary([row(), row(None, error="Timeout")]).endswith("1 failed")


def test_the_handover_check_tells_a_working_backup_from_a_broken_one():
    import asyncio
    from types import SimpleNamespace as N

    from google.genai import types

    def client(backup_says):
        async def create(model, contents, config):
            if model == "backup" and isinstance(backup_says, Exception):
                raise backup_says
            part = (types.Part(text=backup_says) if model == "backup" else
                    types.Part(function_call=types.FunctionCall(name="get_quote", args={}, id="1")))

            async def gen():
                yield N(candidates=[N(content=N(parts=[part]), finish_reason="STOP")])
            return gen()
        return N(aio=N(models=N(generate_content_stream=create)))

    def run(says):
        return asyncio.run(handover(client(says), types, "first", "backup"))
    assert run("It is at 123 dollars.").startswith("ok")
    assert run("I don't know.").startswith("WRONG")
    assert run(RuntimeError("400 signature")).startswith("FAILED")
