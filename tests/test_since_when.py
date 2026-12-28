"""R7: "When did it start falling?" The day as a short story: quiet until a time, then so much in so many minutes. The data
is simulated, but the story has to fit everything else that is said: the same total move, the same story when asked
again, and never a time that hasn't come yet. Written before the code."""
import re
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app import db, fiction
from app.agent.confirm import classify_since_when
from app.agent.tools import run_tool
from app.market.day import day_path, story
from app.market.mock import BASE, STOCKS, MockMarket
from app.voice.session import SESSIONS
from tests.conftest import FakeLLM
from tests.test_hold_on import tidy  # noqa: F401
from tests.test_judge_mode import on  # noqa: F401
from tests.test_slower import ask, read
from tests.test_verified_guests import Call

NY = ZoneInfo("America/New_York")
NOON = datetime(2026, 12, 29, 12, 30, tzinfo=NY)


# ---------------- the day itself ----------------

DAYS = [(datetime(2026, 12, 1) + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(60)]


def test_every_day_adds_up_to_the_move_that_is_quoted():
    shapes = set()
    for d in DAYS:
        for s in BASE:
            pct = MockMarket(lambda d=d: datetime.fromisoformat(d + "T17:00+00:00")).quote(s).change_pct
            p = day_path(s, pct, d)
            shapes.add(p.shape)
            assert p.points[0] == (0, 0.0) and p.points[-1] == (390, pct)
            assert [m for m, _ in p.points] == sorted({m for m, _ in p.points})
            if p.shape == "sudden":
                before = next(v for m, v in p.points if m == p.start)
                after = next(v for m, v in p.points if m == p.start + p.minutes)
                assert round(((100 + after) / (100 + before) - 1) * 100, 1) == p.move and p.move * pct > 0
                assert abs(p.move) >= 0.6 * abs(pct) and 10 <= p.minutes <= 30
                assert p.start + p.minutes <= 85                                       # over by 11, when clock times are used
                assert all(abs(v) <= 0.3 for m, v in p.points if m <= p.start)           # "quiet until"
    assert shapes == {"flat", "steady", "sudden"}


def test_the_same_question_gets_the_same_day():
    assert day_path("NVDA", -4.0, "2026-12-29") == day_path("NVDA", -4.0, "2026-12-29")
    assert len({day_path(s, -4.0, "2026-12-29").start for s in STOCKS}) > 3


@pytest.mark.parametrize("pct,shape", [(0.0, "flat"), (0.3, "flat"), (-0.69, "flat"), (-3.0, "sudden"), (30, "sudden"), (-30, "sudden")])
def test_small_moves_have_no_moment_and_big_ones_do(pct, shape):
    assert {day_path(s, pct, d).shape for s in STOCKS for d in DAYS[:10]} == {shape}


# ---------------- in words ----------------

def words(pct, now=NOON, asked="down", started=None, symbol="NVDA"):
    return story(symbol, pct, now, asked=asked, event_started=started)


def test_a_sudden_drop():
    s = words(-4.0)
    assert re.fullmatch(r"In simulated data, Nvidia was quiet until about 1?\d:\d\d AM New York time\. Then it fell \d(\.\d)? percent in about \d\d "
                        r"minutes, and it's down 4 percent today\.", s), s


def test_the_time_has_already_passed():
    for hour in range(24):
        for sym in STOCKS:
            now = datetime(2026, 12, 29, hour, 0, tzinfo=NY)
            s = words(-4.0, now, symbol=sym)
            m = re.search(r"(\d+):(\d\d) (AM|PM) New York time", s)
            if hour < 11:
                assert m is None and re.search(r"quiet for the first \d\d minutes of the trading day|quiet for about the first hour", s), s
            else:
                at = now.replace(hour=int(m[1]) % 12 + (12 if m[3] == "PM" else 0), minute=int(m[2]))
                assert at >= now.replace(hour=9, minute=30) and at + timedelta(minutes=30) <= now, s


def test_up_slow_and_flat_days():
    assert "Then it rose" in words(5.0, asked="up") and "up 5 percent today" in words(5.0, asked="up")
    steady = next((s, d) for d in DAYS for s in STOCKS if day_path(s, -1.4, d).shape == "steady")
    now = datetime.fromisoformat(steady[1]).replace(hour=13, tzinfo=NY)
    assert re.search(r"fell slowly through the day, with no sudden drop, and it's down 1.4 percent", words(-1.4, now, symbol=steady[0]))
    assert "had no sudden move today" in words(-0.3) and "down 0.3 percent" in words(-0.3) and "unchanged" in words(0.0)


def test_asked_about_a_fall_that_never_was():
    s = words(5.0, asked="down")
    assert s.startswith("In simulated data, Nvidia is up today, not down.") and "Then it rose" in s
    assert words(-5.0, asked="up").startswith("In simulated data, Nvidia is down today, not up.")
    assert "not down" not in words(5.0, asked="any")


def test_a_demo_event_is_told_from_when_it_really_happened():
    started = NOON.timestamp() - 30
    s = words(-6.2, started=started)
    assert re.search(r"quiet until about 20 minutes ago\. Then it fell \d(\.\d)? percent in about 15 minutes, and it's down 6\.2 percent today", s), s
    assert "about 30 minutes ago" in words(-6.2, started=NOON.timestamp() - 10 * 60)
    assert "about an hour ago" in words(-6.2, started=NOON.timestamp() - 42 * 60)
    assert "about 3 hours ago" in words(-6.2, started=NOON.timestamp() - 165 * 60)
    assert "New York" not in s and "simulated data" in s
    night = datetime(2026, 12, 29, 3, 0, tzinfo=NY)
    assert "about 20 minutes ago" in words(-6.2, night, started=night.timestamp())


# ---------------- which words mean it ----------------

@pytest.mark.parametrize("said,way", [
    ("When did it start falling?", "down"), ("When did Nvidia start dropping?", "down"), ("Since when has it been falling?", "down"),
    ("What time did it drop?", "down"), ("When did it go down?", "down"), ("When did it start to fall?", "down"), ("How fast did it fall?", "down"),
    ("When did Tesla start going up?", "up"), ("When did it jump?", "up"), ("When did that happen?", "any"), ("When did it move?", "any"),
    ("How long ago did it drop?", "down"), ("Did it fall all at once?", "down"), ("Was it sudden?", "any"), ("Was the drop sudden?", "down"),
    ("Walk me through the day.", "any"), ("Walk me through Nvidia's day", "any"), ("How did its day go?", "any"), ("Um, when did the drop start?", "down"),
    ("Okay, so when did it start falling today?", "down"), ("When did the market start falling?", "down"), ("When was the drop?", "down"),
])
def test_asking_for_it(said, way):
    assert classify_since_when(said) == way


@pytest.mark.parametrize("said", [
    "", "Why did it fall?", "When does Nvidia report earnings?", "Call me when it falls 5 percent", "Alert me when Tesla drops", "When will it go up?",
    "When did it fall this week?", "When did it last fall?", "When did you call me?", "How did Tesla do this week?", "When did my alert go off?",
    "When should I buy?", "Did it fall?", "How far did it fall?", "When did it start falling, and should I sell?", "What happened?", "How is my day?",
    "When did it fall yesterday?", "Tell me when it moves", "When does the market open?",
])
def test_not_asking_for_it(said):
    assert classify_since_when(said) is None


# ---------------- on the phone ----------------

@pytest.fixture
def c(on, app):  # noqa: F811
    app.state.llm = FakeLLM(["The model answers."])
    call = Call(on)
    call.llm = app.state.llm
    return call


def test_after_a_question_it_means_that_stock(c):
    ask(c, "How is Tesla doing?")
    said, _ = ask(c, "When did it start moving?")
    n = len(c.llm.calls)
    assert said.startswith("In simulated data, Tesla ") and said.endswith("?") and n == 1
    assert ask(c, "When did it start moving?")[0] == said                    # the same story again


def test_a_named_stock_and_the_market(c):
    assert " AMD " in ask(c, "When did AMD start falling?")[0]
    assert SESSIONS[c.sid].recent_symbols == ["AMD"]
    assert "S and P 500" in ask(c, "When did the market start falling?")[0]
    assert c.llm.calls == []


def test_no_stock_yet_or_two_at_once_is_for_the_model(c):
    assert ask(c, "When did it start falling?")[0] == "The model answers."
    assert ask(c, "When did Apple and Tesla start falling?")[0] == "The model answers."


def test_after_show_me_the_numbers_are_the_alerts(c):
    ask(c, "Show me")
    read(c.ws)
    said, _ = ask(c, "When did it start falling?")
    assert "quiet until about 20 minutes ago" in said and "down 6.2 percent today" in said
    assert "The model answers." in ask(c, "Yes")[0]                         # the comparison that was offered


def test_an_open_question_is_not_answered_by_it(c):
    from tests.test_keypad_menu import saved
    for k in "0332":                                                      # an alert for Tesla, read back and not saved yet
        c.keys(k)
    ask(c, "When did it start falling?")
    ask(c, "Yes")
    assert saved(c.sid) == []


def test_the_model_has_it_as_a_tool_too(c):
    from app.agent.tools import ToolContext
    run = lambda ctx, a: c.ws.portal.call(run_tool, ctx, "get_day", a)      # noqa: E731
    r = run(ToolContext(user_id=1, call_sid="CAx", current_turn=lambda: 1, scenario={"NVDA": -6.2}), {"symbol": "Nvidia"})
    assert "error" not in r and r["change_pct_today"] == -6.2 and "down 6.2 percent today" in r["say"] and r["data_mode"] == "simulated"
    assert "error" in run(ToolContext(user_id=1, call_sid="CAx", current_turn=lambda: 1), {"symbol": "ZZZ"})


def test_it_says_nothing_about_why(c):
    ask(c, "How is Tesla doing?")
    assert not re.search(r"because|due to|after news|investors", ask(c, "When did it move?")[0])


def test_made_up_names_in_the_video(monkeypatch, on, app):  # noqa: F811
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "fictional_companies", True)
    app.state.llm = FakeLLM(["x"])
    c = Call(on)
    said, _ = ask(c, f"When did {fiction.NAMES['NVDA']} start falling?")
    assert fiction.NAMES["NVDA"] in said and "Nvidia" not in said


def test_when_a_demo_event_began(c):
    now, run = time.time(), c.ws.portal.call
    me, other = run(db.guest_user, "CAevent1"), run(db.guest_user, "CAevent2")
    run(db.show_judge_market, me, "NVDA", -6.2, now + 900)
    began = run(db.event_times, me, 900)
    assert abs(began["NVDA"] - now) < 5 and run(db.event_times, other, 900) == {}
    run(db.set_override, "TSLA", -5, 30)
    assert abs(run(db.event_times, other, 900)["TSLA"] - now) < 5


def test_utc():
    assert "New York time" in story("NVDA", -4.0, datetime(2026, 12, 29, 17, 30, tzinfo=timezone.utc))


def test_the_market_is_named_like_the_rest_of_the_sentence():
    assert "simulated data, the S and P 500 is down today, not up. It was quiet" in words(-6.2, asked="up", symbol="SPY")


def test_eight_in_the_morning_in_new_york_is_too_early_for_a_clock_time():
    assert "New York time" not in story("NVDA", -4.0, datetime(2026, 12, 29, 13, 0, tzinfo=timezone.utc))
    assert "New York time" in story("NVDA", -4.0, datetime(2026, 7, 29, 15, 30, tzinfo=timezone.utc))      # 11:30 in summer time
