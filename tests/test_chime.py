"""P9: a short sound when something was really saved, so the ear knows it before the sentence is over. The
sound is made by our own code (no one else's recording), and nothing depends on it. Written before the code."""
import asyncio
import io
import json
import struct
import wave

import pytest

from app import db
from app.config import get_settings
from tests.conftest import FakeLLM, post_signed
from tests.test_judge_mode import on  # noqa: F401
from tests.test_no_dead_air import OPEN, Pickup
from tests.test_slower import ask, read
from tests.test_verified_guests import OPEN as CALLS
from tests.test_verified_guests import Call

URL = "https://example.test/sounds/saved.wav"
PLAY = {"type": "play", "source": URL, "interruptible": False}


@pytest.fixture(autouse=True)
def tidy(client):
    yield
    while OPEN:
        OPEN[-1].close()
    for c in list(CALLS):
        c.end()


def test_the_file_is_short_quiet_and_phone_sized(client):
    r = client.get("/sounds/saved.wav")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav" and "max-age" in r.headers["cache-control"]
    with wave.open(io.BytesIO(r.content)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 8000)
        n = w.getnframes()
        x = struct.unpack(f"<{n}h", w.readframes(n))
    assert 0.2 <= n / 8000 <= 0.5
    assert 4000 < max(map(abs, x)) < 14000                       # heard, but never louder than the voice
    assert abs(x[0]) < 300 and abs(x[-1]) < 300                  # no click at either end
    assert client.head("/sounds/saved.wav").status_code == 200
    assert client.get("/sounds/other.wav").status_code == 404 and client.get("/sounds/../config.py").status_code == 404


def test_it_plays_right_before_done(on, app):  # noqa: F811
    c = Call(on)
    ask(c, "How is Tesla?")
    _, other = ask(c, "Alert me if it drops another 2 percent")
    assert other == []                                            # asked, not saved: silence
    text, other = ask(c, "Yes")
    assert text.startswith("Done, saved") and other == [(0, PLAY)]
    _, other = ask(c, "How is Apple?")
    assert other == []
    c.end()


def test_not_for_a_no_or_a_failure(on, app):  # noqa: F811
    c = Call(on)
    ask(c, "How is Tesla?")
    ask(c, "Alert me if it drops another 2 percent")
    assert ask(c, "No")[1] == []
    ask(c, "Alert me if it drops another 2 percent")
    asyncio.run(db.run(lambda x: x.execute("UPDATE operations SET expires_at=1")))
    text, other = ask(c, "Yes")
    assert other == [] and "Done" not in text
    c.end()


def test_when_the_model_confirms_it_plays_once_too(on, app):  # noqa: F811
    class Model:
        async def stream(self, system, history, run_tool=None):
            if "alert" in history[-1].text:
                await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
                yield "I can save an alert for when Nvidia falls 5 percent. Should I save that?"
            else:
                r = await run_tool("confirm_pending", {})
                r = await run_tool("confirm_pending", {})         # a model that asks twice
                yield "Saved. " + r.get("status", "")
    app.state.llm = Model()
    c = Call(on)
    ask(c, "An alert please")
    text, other = ask(c, "Yes that works for me, thanks, sir")
    assert [m for _, m in other] == [PLAY], text
    c.end()


def test_booking_a_call_back_and_a_verified_phone(client, app, owner_alert):
    p = Pickup(client, app)
    p.verdict("human")
    p.reply()
    p.send(type="prompt", voicePrompt="Call me back in 10 minutes", last=True)
    text, other = read(p.ws)
    assert "call you back" in text and other == [(0, PLAY)]
    p.over()


def test_switched_off(on, app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "sounds", False)
    c = Call(on)
    ask(c, "How is Tesla?")
    ask(c, "Alert me if it drops another 2 percent")
    text, other = ask(c, "Yes")
    assert text.startswith("Done, saved") and other == []
    c.end()


def test_an_old_sound_is_not_played_after_an_interruption():
    from app.voice.session import CallSession

    class WS:
        got = []

        async def send_json(self, m):
            self.got.append(m)

    async def go():
        s = CallSession(WS(), "CA1", "inbound", None)
        s._chime()
        s.generation += 1                                         # the caller spoke before it was sent
        w = asyncio.create_task(s.writer())
        await asyncio.sleep(0.05)
        await s.close()
        await w
    asyncio.run(go())
    assert WS.got == []


def test_captions_and_history_hold_no_trace(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["Fine."])
    c = Call(on)
    ask(c, "How is Tesla?")
    ask(c, "Alert me if it drops another 2 percent")
    ask(c, "Yes")
    ask(c, "Thanks a lot for that one")
    assert "sounds/" not in json.dumps(app.state.llm.calls)
    c.end()


def test_the_file_needs_no_login_and_says_nothing(client):
    assert post_signed(client, "/sounds/saved.wav", {}).status_code == 405
