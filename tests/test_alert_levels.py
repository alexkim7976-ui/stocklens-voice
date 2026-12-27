"""L3: "What level should I pick?" gets facts about how much the stock usually moves, never a
recommendation. Written first."""
import asyncio
import re

import pytest

from app.agent.router import plan
from app.agent.tools import ToolContext, run_tool
from app.market.mock import MockMarket, move


def ask(**args):
    ctx = ToolContext(user_id=1, call_sid="CA1", current_turn=lambda: 1)
    return asyncio.run(run_tool(ctx, "get_usual_moves", args))


def test_the_counts_are_right():
    m = MockMarket()
    r = ask(symbol="NVDA", threshold_pct=2)
    days = m.sessions(61)[:-1]
    moves = [abs(move("NVDA", d)) for d in days]
    assert r["sessions"] == 60 == len(moves)
    assert r["typical_move_pct"] == round(sorted(moves)[29] / 2 + sorted(moves)[30] / 2, 1)
    assert r["largest_move_pct"] == max(moves)
    assert r["days_at_least"] == {f"{n:g}%": sum(x >= n for x in moves) for n in (1, 2, 3, 5)}
    assert r["asked"] == {"threshold_pct": 2, "days": sum(x >= 2 for x in moves)}
    assert r["data_mode"] == "simulated"


def test_a_company_name_works_and_odd_input_does_not_break_it():
    assert ask(symbol="Nvidia")["symbol"] == "NVDA"
    for bad in ({"symbol": "XXXX"}, {}, {"symbol": "NVDA", "threshold_pct": -1}, {"symbol": "NVDA", "threshold_pct": "a"}):
        assert "error" in ask(**bad)


def test_today_and_demo_events_do_not_change_what_is_usual():
    m = MockMarket()
    assert m.usual_moves("NVDA") == m.usual_moves("NVDA", None)
    assert m.sessions(1)[0] not in m.sessions(61)[:-1]
    assert m.usual_moves("NVDA")["moves"] == sorted(abs(move("NVDA", d)) for d in m.sessions(61)[:-1])


@pytest.mark.parametrize("said", ["How much does Nvidia usually move?", "Is 5 percent a lot for Nvidia?",
                                  "What level should I pick for Nvidia?", "How often does Nvidia move 3 percent?",
                                  "What's a typical day for Nvidia?"])
def test_the_question_is_looked_up_before_the_model_is_asked(said):
    calls = dict((n, a) for n, a in plan(said))
    assert calls["get_usual_moves"]["symbol"] == "NVDA"
    n = re.search(r"(\d+) percent", said)
    assert calls["get_usual_moves"].get("threshold_pct") == (float(n[1]) if n else None)


def test_ordinary_questions_do_not_pay_for_it():
    for said in ("How is Nvidia doing?", "Alert me if Nvidia drops 5 percent", "Compare Nvidia and AMD"):
        assert "get_usual_moves" not in [n for n, _ in plan(said)]


def test_the_note_forbids_a_recommendation():
    from app.agent.prompt import SYSTEM_PROMPT
    assert "get_usual_moves" in SYSTEM_PROMPT and "never say which level is right" in SYSTEM_PROMPT
    assert "simulated" in ask(symbol="NVDA")["note"] and "not a prediction" in ask(symbol="NVDA")["note"]
