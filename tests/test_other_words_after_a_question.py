"""Found on December 29: asked "Should I save that?" about an earnings reminder, a caller who said something else got "I'm having
trouble" instead of an answer. The open change is described to the model, and that description knew price alerts only.
So: every change that can be proposed, followed by other words, must get an ordinary answer. Written before the fix."""
import json

import pytest

from app.agent.confirm import pending_summary
from app.voice.session import SESSIONS
from tests.test_hold_on import tidy  # noqa: F401
from tests.test_judge_mode import on  # noqa: F401
from tests.test_slower import ask
from tests.test_verified_guests import Call

CHANGES = [
    ("propose_alert", {"symbol": "TSLA", "direction": "down", "threshold_pct": 5}, "TSLA falls 5%"),
    ("propose_alert", {"symbol": "AAPL", "direction": "up", "target_price_usd": 9000}, "AAPL reaches"),
    ("propose_alert", {"symbol": "AMD", "direction": "down", "threshold_pct": 4, "versus_market": True}, "below the S and P 500"),
    ("propose_earnings_reminder", {"symbol": "META"}, "META"),
    ("propose_watchlist_change", {"symbol": "META", "action": "add"}, "META"),
    ("propose_holding_change", {"symbol": "NVDA", "action": "set", "shares": 10}, "NVDA"),
    ("propose_phone_alerts", {}, "verification code"),
]


class Tools:
    def __init__(self):
        self.systems = []

    async def stream(self, system, history, run_tool=None):
        name, _, args = history[-1].text.partition(" ")
        if "{" in args:
            r = await run_tool(name, json.loads(args))
            yield r.get("summary", "No.") + ". Should I save that?"
        else:
            self.systems.append(system)
            yield "It is nine o'clock."


@pytest.mark.parametrize("name,args,part", CHANGES)
def test_other_words_get_an_answer_and_the_model_knows_what_is_open(on, app, name, args, part):  # noqa: F811
    app.state.llm = m = Tools()
    c = Call(on)
    assert "Should I save that?" in ask(c, f"{name} {json.dumps(args)}")[0]
    assert ask(c, "What time is it?")[0] == "It is nine o'clock."
    assert part in m.systems[-1]
    assert "reply_failed" not in [e["kind"] for e in SESSIONS[c.sid].events]


def test_an_alert_to_change_or_delete_too(on, app):  # noqa: F811
    from app import db
    app.state.llm = Tools()
    c = Call(on)
    ask(c, 'propose_earnings_reminder {"symbol": "META"}')
    ask(c, "Yes")
    ask(c, 'propose_alert {"symbol": "TSLA", "direction": "down", "threshold_pct": 5}')
    ask(c, "Yes")
    for a in c.ws.portal.call(db.list_alerts, SESSIONS[c.sid].user_id):
        ask(c, "propose_delete_alert " + json.dumps({"alert_id": a["id"]}))
        assert ask(c, "What time is it?")[0] == "It is nine o'clock."
        if a["kind"] != "earnings":
            ask(c, "propose_update_alert " + json.dumps({"alert_id": a["id"], "threshold_pct": 8}))
            assert ask(c, "What time is it?")[0] == "It is nine o'clock."


@pytest.mark.parametrize("kind,payload", [
    ("schedule_briefing", {"action": "schedule", "label": "tomorrow at 10 AM"}), ("schedule_briefing", {"action": "cancel"}),
    ("run_demo", {"symbol": "AMD", "change_pct": -7}), ("pause_alerts", {"action": "pause", "symbol": None, "label": "for 2 hours"}),
    ("pause_alerts", {"action": "resume", "symbol": "AMD"}), ("set_pref", {"brevity": "brief"}), ("watch_remove", {"symbol": "AMD"}),
    ("holding_remove", {"symbol": "AMD"}), ("delete_alert", {"alert_id": 3}),
])
def test_the_owners_changes(kind, payload):
    assert pending_summary(kind, json.dumps(payload))
