"""H: a caller who calls back within minutes picks up where they left off. Caller ID can be
spoofed, so only stock names are remembered, under a keyed hash, briefly, once."""
import asyncio
import json
import time

import pytest

from app import db
from tests.conftest import ACCOUNT, hang_up, post_signed, sign

ME = "+12025550171"


@pytest.fixture(autouse=True)
def clean(client):
    def q(c):
        c.execute("DELETE FROM resume_points")
        c.execute("DELETE FROM rate_events")
    asyncio.run(db.run(q))


def dial(client, sid, frm=ME):
    return post_signed(client, "/voice/incoming", {"CallSid": sid, "AccountSid": ACCOUNT, "From": frm,
                                                      "StirVerstat": "TN-Validation-Passed-A"}).text


def talk(client, sid, *lines):
    replies = []
    with client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})}) as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": sid, "accountSid": ACCOUNT}))
        for text in lines:
            ws.send_text(json.dumps({"type": "prompt", "voicePrompt": text, "last": True}))
            out = ""
            while True:
                m = ws.receive_json()
                out += m.get("token", "")
                if m.get("last"):
                    break
            replies.append(out)
        hang_up(ws, lambda: asyncio.run(db.get_call(sid))["ended_at"] is not None)
        time.sleep(0.05)
    return replies


def test_calling_back_picks_up_the_stock_once(client, app):
    assert "Welcome back" not in dial(client, "CAres1")
    talk(client, "CAres1", "How is Nvidia?")
    twiml = dial(client, "CAres2")
    assert "Welcome back" in twiml and "Nvidia" in twiml and "simulated" in twiml and "not investment advice" in twiml
    talk(client, "CAres2")
    assert "Welcome back" not in dial(client, "CAres3")


def test_yes_to_picking_up_fetches_that_stock(client, app):
    seen = []

    class Grab:
        async def stream(self, system, history, run_tool=None):
            seen.append(system)
            yield "Okay."
    dial(client, "CAres4")
    talk(client, "CAres4", "How is Tesla?")
    app.state.llm = Grab()
    dial(client, "CAres5")
    talk(client, "CAres5", "Yes")
    assert '"symbol": "TSLA"' in seen[-1]


@pytest.mark.parametrize("ending", [["How is Nvidia?", "Goodbye"], ["tell me a joke"]])
def test_nothing_to_resume(client, ending):
    dial(client, "CAres6" + ending[0][:3].strip())
    talk(client, "CAres6" + ending[0][:3].strip(), *ending)
    assert "Welcome back" not in dial(client, "CAres7" + ending[0][:3].strip())


def test_others_hidden_numbers_and_old_calls_get_nothing(client):
    dial(client, "CAres8")
    talk(client, "CAres8", "How is Nvidia?")
    assert "Welcome back" not in dial(client, "CAres9", "+12025550172")
    asyncio.run(db.run(lambda c: c.execute("UPDATE resume_points SET expires_at=1")))
    assert "Welcome back" not in dial(client, "CAresA")
    for i, hidden in enumerate(("anonymous", "+266696687", "")):           # shared by many callers
        dial(client, f"CAresH{i}", hidden)
        talk(client, f"CAresH{i}", "How is Nvidia?")
        assert "Welcome back" not in dial(client, f"CAresG{i}", hidden)


def test_no_phone_number_is_stored(client):
    dial(client, "CAresP")
    talk(client, "CAresP", "How is Nvidia?")

    def dump(c):
        return [dict(r) for t in ("resume_points", "calls") for r in c.execute(f"SELECT * FROM {t}")]
    rows = asyncio.run(db.run(dump))
    assert "2025550171" not in json.dumps(rows)
    assert next(r for r in rows if r.get("call_sid") == "CAresP")["caller_key"] is None   # link dropped at hang-up
