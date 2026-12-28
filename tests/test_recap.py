"""R8: before a call ends, one line with what was saved on it. Only what is really saved now, only what this caller can count
on ("I'll call you" is said to phones that will ring), and nothing when nothing was saved. Written before the code."""
import json

import pytest

from app import db
from app.voice.session import SESSIONS
from tests.test_hold_on import tidy  # noqa: F401
from tests.test_judge_mode import on  # noqa: F401
from tests.test_slower import ask
from tests.test_verified_guests import Call

BYE = "Thanks for calling StockLens Voice. Goodbye!"


class Tools:
    """Calls the tool that the words name, and reads the summary out."""
    calls = 0

    async def stream(self, system, history, run_tool=None):
        self.calls += 1
        name, _, args = history[-1].text.partition(" ")
        if "{" not in args:
            yield "Something else."
            return
        r = await run_tool(name, json.loads(args))
        yield r.get("summary", "No.") + ". Should I save that?"


@pytest.fixture
def c(on, app):  # noqa: F811
    app.state.llm = Tools()
    return Call(on)


def do(c, name, answer="Yes", **args):
    ask(c, f"{name} {json.dumps(args)}")
    return ask(c, answer)[0] if answer else ""


def bye(c, words="Goodbye"):
    said, others = ask(c, words)
    return said


def alert(c, symbol="NVDA", pct=5, **k):
    return do(c, "propose_alert", symbol=symbol, direction="down", threshold_pct=pct, **k)


def rings(c):
    ask(c, "How is Apple?")                                                  # so that the conversation has surely begun
    SESSIONS[c.sid].tool_ctx.can_call = True


def test_nothing_saved_nothing_said(c):
    ask(c, "How is Apple?")
    assert bye(c) == BYE


def test_an_alert_that_will_ring(c):
    rings(c)
    alert(c)
    assert bye(c) == f"Before you go: I'll call you when Nvidia falls 5 percent or more in a day. {BYE}"


def test_an_alert_that_will_not_ring_says_so(c):
    alert(c)
    assert bye(c) == ("Before you go: your alert for when Nvidia falls 5 percent or more in a day is saved, but it won't ring this phone. " + BYE)


def test_two_and_more(c):
    rings(c)
    alert(c)
    alert(c, "TSLA", 3)
    assert bye(c) == ("Before you go: I'll call you when Nvidia falls 5 percent or more in a day, and I'll call you when Tesla falls 3 percent "
                      f"or more in a day. {BYE}")


def test_a_long_list_stays_short(c):
    rings(c)
    for s in ("NVDA", "TSLA", "AAPL", "AMD"):
        alert(c, s)
    said = bye(c)
    assert "Nvidia" in said and "Tesla" in said and "Apple" not in said and "2 more changes are saved too." in said and len(said.split()) < 50


def test_only_what_is_still_there(c):
    rings(c)
    alert(c)
    alert(c, "TSLA", 3)
    uid = SESSIONS[c.sid].user_id
    first = c.ws.portal.call(db.list_alerts, uid)[0]["id"]
    do(c, "propose_delete_alert", alert_id=first)
    said = bye(c)
    assert "Nvidia" not in said and "Tesla falls 3 percent" in said


def test_a_changed_alert_is_told_as_it_is_now(c):
    rings(c)
    alert(c)
    uid = SESSIONS[c.sid].user_id
    do(c, "propose_update_alert", alert_id=c.ws.portal.call(db.list_alerts, uid)[0]["id"], threshold_pct=8)
    said = bye(c)
    assert said.count("Nvidia") == 1 and "falls 8 percent" in said and "5 percent" not in said


@pytest.mark.parametrize("name,args,words", [
    ("propose_watchlist_change", {"symbol": "TSLA", "action": "add"}, "Tesla is on your watchlist"),
    ("propose_holding_change", {"symbol": "NVDA", "action": "set", "shares": 10}, "I noted 10 shares of Nvidia"),
    ("propose_earnings_reminder", {"symbol": "META"}, "I'll call you the day before Meta's simulated earnings"),
    ("propose_alert", {"symbol": "AAPL", "direction": "up", "target_price_usd": 9000}, "I'll call you when Apple reaches 9000 dollars or more"),
    ("propose_alert", {"symbol": "AMD", "direction": "down", "threshold_pct": 4, "versus_market": True}, "I'll call you when AMD falls 4 percent or more below"),
])
def test_other_things_that_can_be_saved(c, name, args, words):
    rings(c)
    do(c, name, **args)
    said = bye(c)
    assert said.startswith(f"Before you go: {words}") and said.endswith(BYE), said


def test_added_and_removed_again_is_not_told(c):
    do(c, "propose_watchlist_change", symbol="TSLA", action="add")
    do(c, "propose_watchlist_change", symbol="TSLA", action="remove")
    assert bye(c) == BYE


def test_an_answer_that_never_came_is_told(c):
    alert_text = ask(c, 'propose_alert {"symbol": "NVDA", "direction": "down", "threshold_pct": 5}')[0]
    assert "Should I save that?" in alert_text
    assert bye(c) == f"Your last change wasn't saved. {BYE}"
    assert c.ws.portal.call(db.list_alerts, SESSIONS[c.sid].user_id) == []


def test_a_no_is_not_told(c):
    alert_no = do(c, "propose_alert", answer="No", symbol="NVDA", direction="down", threshold_pct=5)
    assert "won't make that change" in alert_no
    assert bye(c) == BYE


def test_last_weeks_alerts_are_not_told(on, app):  # noqa: F811
    app.state.llm = Tools()
    a = Call(on)
    alert(a)
    uid = SESSIONS[a.sid].user_id
    b = Call(on)
    ask(b, "How is Apple?")
    SESSIONS[b.sid].user_id = SESSIONS[b.sid].tool_ctx.user_id = uid
    assert bye(b) == BYE


def test_the_time_limit_tells_it_too(c):
    rings(c)
    alert(c)
    c.ws.portal.call(SESSIONS[c.sid].end, "time_limit")
    from tests.test_slower import read
    said, _ = read(c.ws)
    assert said.startswith("Before you go: I'll call you when Nvidia") and "I need to wrap up this call now." in said


def test_silence_and_voicemail_say_nothing_about_it(c):
    alert(c)
    c.ws.portal.call(SESSIONS[c.sid].end, "silence")
    from tests.test_slower import read
    assert "Nvidia" not in read(c.ws)[0]


def test_a_broken_database_still_says_goodbye(c, monkeypatch):
    alert(c)

    async def broken(*a, **k):
        raise RuntimeError("no")
    monkeypatch.setattr(db, "committed_operations", broken)
    assert bye(c) == BYE


def test_the_call_ends_right_after(c):
    alert(c)
    c.ws.send_json({"type": "prompt", "voicePrompt": "Goodbye", "last": True})
    kinds = []
    while "end" not in kinds:
        kinds.append(c.ws.receive_json()["type"])
    assert kinds.count("text") == 1
