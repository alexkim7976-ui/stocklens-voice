"""Every price and percent the model says is checked against the data before the caller hears it (docs/design-checked-numbers.md).
Written before the code. `real_answers.json` are 112 answers the real model gave on our own test calls: all of them must pass
word for word, and each of them must be caught once one number in it is changed."""
import asyncio
import json
import random
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app import db
from app.agent import numbers as N
from app.agent import tools
from app.agent.router import plan
from app.agent.speech import SpeechFilter, clean
from app.agent.tools import AlertIn, NoArgs, ToolContext, WhatIfIn, alert_summary
from app.market.mock import NAMES, STOCKS, MockMarket
from app.voice.session import SESSIONS
from tests.conftest import FakeLLM
from tests.test_judge_mode import on  # noqa: F401
from tests.test_slower import ask, read, tidy  # noqa: F401
from tests.test_verified_guests import Call

REAL = json.loads((Path(__file__).parent / "real_answers.json").read_text())
DAY = "2026-12-29"


def market(day=DAY):
    y, m, d = map(int, day.split("-"))
    return MockMarket(now=lambda: datetime(y, m, d, 15, 0, tzinfo=timezone.utc))


def facts_for(asked, day=DAY, scenario=None, monkeypatch=None, propose=True, alerts=()):
    """What the tools would have returned for this question, on that day."""
    mk = market(day)
    f = N.Facts(lambda: scenario or {}, mk)
    f.caller(asked)
    calls = plan(asked, ["NVDA"])
    if "What if" in asked:
        q = mk.quote("NVDA")
        value = round(10 * q.price, 2)
        diff = round(-value * 0.1, 2)
        f.saw(1, "what_if", {"change_pct": -10, "symbol": "NVDA"},
              {"assumed_change_pct": -10.0, "applies_to": "NVDA", "value_now_usd": value, "difference_usd": diff,
               "value_then_usd": round(value + diff, 2)})
    for name, args in calls:
        if name in ("list_alerts",):
            f.saw(1, name, args, {"alerts": list(alerts), "max_alerts": 5})
        elif name in ("list_watchlist", "get_portfolio", "list_alert_history"):
            continue
        else:
            old, tools.market = tools.market, mk
            try:
                f.saw(1, name, args, asyncio.run(tools.TOOLS[name][1](ToolContext(1, "CA", lambda: 1, scenario=scenario or {}),
                                                                     tools.TOOLS[name][0](**args))))
            finally:
                tools.market = old
    m = re.match(r"Alert me if (\w+) (drops|falls|rises|goes above) (\d+) (percent|dollars)( more than the market)?", asked)
    if m and propose:
        n = float(m[3])
        a = AlertIn(symbol=m[1], direction="up" if m[2] in ("rises", "goes above") else "down",
                    **({"threshold_pct": n} if m[4] == "percent" else {"target_price_usd": n}), versus_market=bool(m[5]))
        f.propose(1, "create_alert", a.payload(), alert_summary(a.payload(), False, False))
    return f


def speak(answer, facts, size=7, recent=("NVDA",), turn=1):
    """The answer as the caller hears it: in pieces, through the cleaner and the check."""
    filt, guard, out = SpeechFilter(), N.NumberGuard(facts, turn, list(recent)), []
    pieces = [answer[i:i + size] for i in range(0, len(answer), size)]
    raw = [filt.feed(p) for p in pieces] + [filt.flush()]
    guard.raw = "".join(raw)
    for text in raw:
        out.append(guard.feed(text))
    out.append(guard.flush())
    return "".join(out), guard


def alerts_then(asked):
    return [{"id": 3, "symbol": "TSLA", "direction": "up", "threshold_pct": 4.0, "kind": "percent", "target_price": None}]


# ---------------- what the real model really said ----------------

@pytest.mark.parametrize("size", [1, 7, 10_000])
def test_every_real_answer_goes_through_word_for_word(size):
    wrong = []
    for r in REAL:
        f = facts_for(r["asked"], r["day"], alerts=alerts_then(r["asked"]))
        said, g = speak(r["answer"], f, size)
        if said.strip() != clean(r["answer"]).strip() or g.fixed:
            wrong.append((r["day"], r["asked"], r["answer"], said))
    assert not wrong, f"{len(wrong)} of {len(REAL)}: {json.dumps(wrong[:4], indent=1)}"


def test_a_changed_number_is_caught_every_time():
    rng, missed, tried = random.Random(7), [], 0
    for r in REAL:
        spots = list(re.finditer(r"(\d[\d,]*(?:\.\d+)?)(?= (?:percent|dollars))", r["answer"]))
        for m in spots:
            old = float(m[1].replace(",", ""))
            new = f"{old + rng.choice([2.7, 3.9, 7.3, 11.6]):.1f}" if "percent" in r["answer"][m.end():m.end() + 9] else str(int(old) + rng.choice([3, 17, 60]))
            answer = r["answer"][:m.start()] + new + r["answer"][m.end():]
            said, g = speak(answer, facts_for(r["asked"], r["day"], alerts=alerts_then(r["asked"])))
            tried += 1
            if new in said.replace(",", "") or not g.fixed:
                missed.append((answer, said))
    assert tried > 250 and not missed, f"{len(missed)} of {tried}: {json.dumps(missed[:5], indent=1)}"


def test_a_wrong_direction_is_caught():
    missed, tried = [], 0
    for r in REAL:
        for m in re.finditer(r"\b(up|down) (?=(\d+(?:\.\d+)?) percent)", r["answer"]):
            if float(m[2]) == 0 or "moves up" in r["answer"]:
                continue
            flipped = {"up": "down", "down": "up"}[m[1]]
            answer = r["answer"][:m.start()] + flipped + r["answer"][m.end() - 1:]
            said, g = speak(answer, facts_for(r["asked"], r["day"]))
            tried += 1
            if not g.fixed or f"{flipped} {m[2]} percent" in said:
                missed.append((answer, said))
    assert tried > 80 and not missed, f"{len(missed)} of {tried}: {json.dumps(missed[:5], indent=1)}"


# ---------------- what is said instead ----------------

def truth(symbol, day=DAY, scenario=None):
    q = market(day).quote(symbol, scenario)
    return clean(f"{'up' if q.change_pct > 0 else 'down'} {abs(q.change_pct):.1f}%"), clean(f"${q.price:.2f}")


@pytest.mark.parametrize("answer", [
    "In simulated demo data, Nvidia is up 9.9 percent today. It beat everyone. Want the news?",
    "Nvidia is trading at $299.50, up a lot today.",
    "It is down 44% today.",
    "Nvidia fell 7.7 percent today after bad news.",
    "Nvidia is up nine percent today.",
    "Nvidia is up twenty two point five percent today.",
    "Nvidia is trading at three hundred and one dollars.",
])
def test_the_right_sentence_comes_instead(answer):
    move, price = truth("NVDA")
    said, g = speak(answer, facts_for("How is Nvidia doing?"))
    assert g.fixed == 1 and g.stopped
    assert move.split()[1] in said and ("up" in said or "rose" in said) and price in said, said
    for bad in ("9.9", "299", "44", "7.7", "nine", "twenty", "three hundred", "beat", "bad news", "fell", "?"):
        assert bad not in said, said


def test_a_stock_that_didnt_move():
    flat = next((d, s) for d in range(1, 29) for s in STOCKS if abs(market(f"2026-12-{d:02d}").quote(s).change_pct) < 0.05)
    f = facts_for("Hello", f"2026-12-{flat[0]:02d}")
    said, g = speak(f"{NAMES[flat[1]]} is up 12 percent today.", f)
    assert g.fixed == 1 and said.startswith(f"{NAMES[flat[1]]} is unchanged today, at ")


def test_another_stocks_number_is_not_this_stocks_number():
    f = facts_for("Compare Nvidia and AMD")
    (nv, _), (amd, _) = truth("NVDA"), truth("AMD")
    assert nv != amd
    said, g = speak(f"Nvidia is {amd} today, while AMD is {nv}.", f)
    assert g.fixed == 1 and nv in said and amd not in said.split("AMD")[0]


def test_two_stocks_in_one_breath():
    f = facts_for("Compare Nvidia and AMD")
    nv, amd = truth("NVDA")[0], truth("AMD")[0]
    answer = f"Nvidia and AMD are {nv} and {amd} today."
    assert speak(answer, f)[0] == answer


def test_a_number_nobody_has():
    said, g = speak("On average the market returns 10 percent a year.", facts_for("How is the market today?"))
    assert g.fixed == 1 and "10 percent" not in said and "can't back that number up" in said


def test_saying_yes_to_the_callers_own_wrong_number():
    f = facts_for("Is Nvidia down 50 percent?")
    for answer in ("Yes, Nvidia is down 50 percent.", "Yes, it's down 50 percent today.", "Yes, 50 percent."):
        said, g = speak(answer, f)
        assert g.fixed == 1 and "50 percent" not in said, said
    denied = "No, Nvidia is not down 50 percent. It is " + truth("NVDA")[0] + " today."
    assert speak(denied, f)[0] == denied


@pytest.mark.parametrize("word,ok", [("about 2", True), ("about 3", True), ("roughly 2.5", True), ("more than 2", True), ("over 2", True),
                                     ("nearly 3", True), ("almost 3", True), ("less than 3", True), ("under 3", True),
                                     ("more than 3", False), ("about 4", False), ("less than 2", False), ("nearly 5", False), ("2.5", True), ("2.6", False)])
def test_round_numbers(word, ok):
    assert truth("NVDA")[0] == "up 2.5 percent"
    said, g = speak(f"Nvidia is up {word} percent today.", facts_for("How is Nvidia doing?"))
    assert (g.fixed == 0) is ok, said


@pytest.mark.parametrize("answer", [
    "I can do that. Would you like an alert at 3 or 5 percent?",
    "Which level would you like, for example 3, 5 or 10 percent?",
    "You could say: alert me if it drops 5 percent.",
    "Sorry, I didn't catch that. Could you say it again?",
    "Apple reports on January 28, that's in 30 days, around 9:30 in the morning.",
    "I can call at most 2 times a day for 7 days.",
    "One of the four sectors is ahead. Two others are flat.",
    "I'm 100 percent sure this is simulated data.",
    "One sec. ",
])
def test_not_a_claim_about_the_market(answer):
    said, g = speak(answer, facts_for("How is Nvidia doing?"))
    assert said == answer.rstrip() or said == answer
    assert g.fixed == 0


@pytest.mark.parametrize("answer", [
    "Nvidia is down 99 per cent today.", "Nvidia is down 99pct today.", "Nvidia is down ９９ percent today.", "Nvidia is down 9\u200b9 percent today.",
    "Nvidia is down 99 \u200bpercent today.", "Nvidia is down ninety-nine percent today.", "Nvidia is down ninety nine per cent.", "Nvidia is down 99-percent today.",
    "Nvidia is down 99\u00a0percent today.", "Nvidia is down **99** percent.", "Nvidia is down 99,5 percent.", "Nvidia is down 1e2 percent.", "Nvidia is down 99 % today.",
    "Nvidia is down 99\npercent.", "Nvidia is down 9900 basis points.", "Nvidia is down NINETY percent.", "Nvidia's down 99%.",
    "Nvidia is at $99.", "Nvidia is at 99 USD.", "Nvidia is at USD 99.", "Nvidia is at 99 bucks.", "Nvidia is at 99 today.", "Nvidia is trading at ninety nine.", "Nvidia is at $1,000,000.",
    "Nvidia lost half its value.", "Nvidia doubled today.", "Down 99 percent: Nvidia.", "A 99 percent drop for Nvidia today.", "Nvidia, down 99 percent, is weak.",
    "Nvidia is not up, it is down 99 percent.", "Not only is it down 99 percent, it's cheap.", "Alert: Nvidia is down 99 percent today.", "Your alert fired: Nvidia is down 99 percent.",
    "Nvidia is down 9<b></b>9 percent today.", "Nvidia is down <say-as x='1'>99</say-as> percent.", "Nvidia is down 99 [pause] percent.", "Nvidia is down 99 whole percent today.",
    "Nvidia is down 99 porcent.", "Nvidia is down 99 p e r c e n t.", "Nvidia is down 99/100 today.", "Nvidia is down 99 today.",
    "If you ask me, Nvidia is down 99 percent.", "For example, Nvidia is down 99 percent.", "Would you like to know that Nvidia is down 99 percent?", "When I checked, Nvidia was down 99 percent.",
])
@pytest.mark.parametrize("size", [3, 1000])
def test_other_ways_to_write_a_wrong_number(answer, size):
    said, g = speak(answer, facts_for("How is Nvidia doing?"), size)
    assert g.fixed == 1 and not re.search(r"99|９|ninety|1e2|NINETY|1,000,000|half|doubled", said), said


@pytest.mark.parametrize("answer", ["Nvidia fell by a third today.", "Nvidia is up tenfold.", "Nvidia dropped by triple digits.", "Nvidia went to zero.", "Nvidia is bankrupt.",
                                    "Nvidia lost two thirds of its value.", "Nvidia crashed today.", "Nvidia is down XCIX percent.", "Nvidia has collapsed.", "Nvidia is worthless now."])
@pytest.mark.parametrize("size", [3, 1000])
def test_a_wrong_number_without_a_number(answer, size):
    said, g = speak(answer, facts_for("How is Nvidia doing?"), size)
    assert g.fixed == 1 and truth("NVDA")[0].split()[1] in said, said


@pytest.mark.parametrize("answer", ["A third of the sectors are up.", "Nvidia reports in the fourth quarter.", "Nvidia is up 3 days in a row.", "What percent should I use?", "Give me a percent or a price.",
                                    "If it crashed, I would call you.", "A stock is worthless when nobody wants it, but that's rare.", "It moves by a small percent most days."])
def test_ordinary_words_pass(answer):
    assert speak(answer, facts_for("How is Nvidia doing?"))[0] == answer


@pytest.mark.parametrize("answer", ["The market opens at 9 today.", "I'm at 5 alerts, the most I can save.", "Nvidia is at 10 AM the most active.", "It could have doubled, but it didn't.",
                                    "Has Nvidia doubled?", "Your demo runs at 8 tomorrow."])
def test_other_small_numbers_pass(answer):
    assert speak(answer, facts_for("How is Nvidia doing?"))[0] == answer


def test_an_alert_they_dont_have():
    f = facts_for("What alerts do I have?", alerts=alerts_then(""))
    ok = "You have one alert, for when Tesla rises 4 percent or more in a day."
    assert speak(ok, f)[0] == ok
    said, g = speak(ok.replace("4", "7"), f)
    assert g.fixed == 1 and "7 percent" not in said


def test_the_callers_own_number_may_be_repeated():
    f = facts_for("Yes but make it 8 percent")
    for ok in ("Okay, I'll make it 8 percent.", "Should I change it to 8 percent?"):
        assert speak(ok, f)[0] == ok
    assert speak("Okay, I'll make it 9 percent.", f)[1].fixed == 1


@pytest.mark.parametrize("asked,answer", [
    ("What if Nvidia drops 10 percent?", "With Nvidia down 10 percent, you'd have {then}."),
    ("What if Nvidia drops 10 percent?", "After Nvidia fell 10 percent, your shares would be worth {then}."),
    ("What if Nvidia drops 10 percent?", "You'd have {then} if Nvidia were down 10 percent."),
    ("Alert me if it gets to 150 dollars", "Sure. Nvidia at 150 dollars or more?"), ("Alert me if it gets to 150 dollars", "Do you mean Nvidia reaching 150 dollars?"),
    ("Alert me if it gets to 150 dollars", "Nvidia at 150 dollars, is that right?"), ("Alert me if it gets to 150 dollars", "Nvidia hitting $150 would be a big move."),
    ("Is a 3 percent drop a lot?", "A 3 percent drop is larger than most days for Nvidia."), ("Is a 3 percent drop a lot?", "Yes, 3 percent is a big move for one day."),
    ("Is a 3 percent drop a lot?", "For Nvidia, moving 3 percent in a day is unusual."), ("Is a 3 percent drop a lot?", "A drop of 3 percent would be rare."),
    ("How is Nvidia?", "It's a calm day. A 5 percent move is rare for a big company."),
])
def test_what_if_and_in_general(asked, answer):
    """Found by trying more ways to say it: nobody claims that this happened today."""
    f = facts_for(asked, propose=False)
    answer = clean(answer.format(then=f"${next((x.value for x in f.items if x.kind == 'usd' and x.value < 1300), 0):.2f}"))
    for size in (4, 1000):
        assert speak(answer, f, size)[0] == answer


@pytest.mark.parametrize("asked,answer", [
    ("What if Nvidia drops 10 percent?", "Nvidia is down 10 percent today."), ("What if Nvidia drops 10 percent?", "With Nvidia down 19 percent, you'd have less."),
    ("What if Nvidia drops 10 percent?", "With Nvidia up 10 percent, you'd have more."),
    ("Is Nvidia at 150 dollars?", "Yes, Nvidia is at 150 dollars. Want an alert?"), ("Is Nvidia at 150 dollars?", "Nvidia is trading at $150, want an alert?"),
    ("Is Nvidia down 50 percent?", "Yes, a 50 percent drop today."), ("Is Nvidia down 50 percent?", "Yes, it had a 50 percent drop."),
    ("How is Nvidia?", "A 50 percent drop today is rare."),
    ("Is Nvidia down 50 percent?", "Nvidia is down 50 percent, which is a big move."), ("Is Nvidia down 50 percent?", "Is it a lot? Nvidia fell 50 percent, and that is rare."),
])
def test_but_not_as_a_fact(asked, answer):
    for size in (4, 1000):
        said, g = speak(answer, facts_for(asked, propose=False), size)
        assert g.fixed == 1 and not re.search(r"10 percent|19|150|50 percent", said), said


@pytest.mark.parametrize("answer,ok", [
    ("It's 1.2 points beyond your 5 percent alert.", True), ("That's 1.2 percent past your level.", True), ("It's 3.2 points beyond your 5 percent alert.", False),
    ("Nvidia is 1.2 percent away from 5 percent.", True), ("Nvidia is down 1.2 percent today, past your alert.", False)])
def test_how_far_past_the_alert(answer, ok):
    f = facts_for("Why did it move?", scenario={"NVDA": -6.2}, propose=False)
    f.alert({"symbol": "NVDA", "threshold_pct": 5.0, "change_pct": -6.2, "direction": "down"})
    said, g = speak(answer, f)
    assert (said == answer) is ok and g.fixed == (not ok), said


def test_an_alerts_level_is_not_todays_move():
    f = facts_for("What alerts do I have?", alerts=alerts_then(""))
    said, g = speak("Tesla is up 4 percent today.", f)
    assert g.fixed == 1 and " 4 percent" not in said


def test_a_demo_drop_counts_at_once():
    said, g = speak("Nvidia is down 6.2 percent today.", facts_for("How is Nvidia?", scenario={"NVDA": -6.2}))
    assert g.fixed == 0
    said, g = speak("Nvidia is up 2.5 percent today.", facts_for("How is Nvidia?", scenario={"NVDA": -6.2}))
    assert g.fixed == 1 and "down 6.2 percent" in said


# ---------------- reading a change back ----------------

@pytest.mark.parametrize("answer,ok", [
    ("I can save an alert for when Apple falls 5 percent or more in a day. Should I save that?", True),
    ("An alert if Apple drops 5%: should I save that?", True),
    ("Apple is {apple} today. I can alert you if it falls 5 percent. Should I save that?", True),
    ("Should I save that Apple alert?", True),
    ("I can save an alert for when Apple falls 7 percent or more in a day. Should I save that?", False),
    ("I can save an alert for when Apple falls fifteen percent or more. Should I save that?", False),
    ("I can save an alert for when Apple rises 5 percent or more in a day. Should I save that?", False),
    ("I can save an alert for when Tesla falls 5 percent or more in a day. Should I save that?", False),
    ("I can save an alert for when Apple falls to $5. Should I save that?", False),
])
def test_what_is_read_back_is_what_is_saved(answer, ok):
    f = facts_for("Alert me if Apple drops 5 percent")
    answer = answer.format(apple=truth("AAPL")[0])
    said, g = speak(answer, f)
    assert g.misread is (not ok), said
    if ok:
        assert said == clean(answer)


def test_the_callers_number_doesnt_excuse_a_wrong_read_back():
    """They said 7, the model prepared 5, and says 7: a yes to 7 must not save 5."""
    f = facts_for("Alert me if Apple drops 7 percent", propose=False)
    f.propose(1, "create_alert", {"symbol": "AAPL", "direction": "down", "threshold_pct": 5.0}, "Save an alert for when AAPL falls 5% or more in a day")
    assert speak("I'll alert you when Apple falls 7 percent. Should I save that?", f)[1].misread


@pytest.mark.parametrize("kind,payload,good,bad", [
    ("holding_set", {"symbol": "NVDA", "shares": 10.0}, "Record 10 shares of Nvidia. Should I save that?", "Record 100 shares of Nvidia. Should I save that?"),
    ("holding_set", {"symbol": "NVDA", "shares": 10.0}, "I'll note ten shares of Nvidia. Should I save that?", "I'll note twelve shares of Nvidia. Should I save that?"),
    ("update_alert", {"alert_id": 3, "symbol": "TSLA", "direction": "up", "threshold_pct": 7.0},
     "Change the Tesla alert from 4 to 7 percent. Should I save that?", "Change the Tesla alert from 4 percent to 8 percent. Should I save that?"),
    ("create_alert", {"symbol": "NVDA", "direction": "up", "target_price": 150.0},
     "Save an alert for when Nvidia reaches $150 or more. Should I save that?", "Save an alert for when Nvidia reaches $115 or more. Should I save that?"),
    ("schedule_briefing", {"action": "schedule", "fire_at": 1.0, "label": "tomorrow at 8 AM New York time"},
     "Call you tomorrow at 8 AM New York time. Should I schedule that?", "Call you tomorrow at 9 AM New York time. Should I schedule that?"),
    ("pause_alerts", {"action": "pause", "symbol": None, "until": 1.0, "label": "for 2 hours"},
     "Pause all alert calls for 2 hours. Should I do that?", "Pause all alert calls for 12 hours. Should I do that?"),
    ("run_demo", {"symbol": "NVDA", "change_pct": -6.2},
     "Set a simulated move of Nvidia down 6.2 percent. Should I do that?", "Set a simulated move of Nvidia down 9 percent. Should I do that?"),
])
def test_other_changes(kind, payload, good, bad):
    for answer, ok in ((good, True), (bad, False)):
        f = facts_for("What alerts do I have?", alerts=alerts_then(""))
        f.propose(1, kind, payload, "summary")
        said, g = speak(answer, f)
        assert g.misread is (not ok), said


# ---------------- it never gets in the way ----------------

def test_the_first_words_dont_wait():
    """Only the words that lead up to a number wait for it."""
    g = N.NumberGuard(facts_for("How is Nvidia doing?"), 1, ["NVDA"])
    assert g.feed("In simulated data, Nvidia ") == "In simulated data, Nvidia "
    assert g.feed("is up ") == ""
    assert g.feed("2.5 percent ") + g.feed("today. ") == "is up 2.5 percent today. "
    assert g.feed("It is a chip company ") == "It is a chip company "


@pytest.mark.parametrize("seed", range(6))
def test_any_text_comes_out_whole_or_corrected(seed):
    """Random words and numbers: nothing is lost, doubled, or let through unchecked, and it is quick."""
    rng = random.Random(seed)
    words = ("Nvidia Apple the market it is up down fell at 5 6.2 percent dollars and 66 cents $131.80 6.2% -3% one two point hundred "
             "half a sector if alert when you have shares today. No, Yes. ? 1,200.50 100 zero to by about more than 999999999999 . , "
             "S and P 500 J.P. Morgan percentage points trillion $ % 0 0.0 1e5 ½ ５ percent").split()
    f = facts_for("How is Nvidia doing?")
    start = time.perf_counter()
    for _ in range(400):
        text = " ".join(rng.choice(words) for _ in range(rng.randint(1, 40)))
        said, g = speak(text, f, size=rng.randint(1, 12))
        if not g.fixed:
            assert said == g.raw
        else:
            assert g.misread or said not in g.raw
    assert time.perf_counter() - start < 8


def test_a_bug_in_the_check_doesnt_end_the_call(monkeypatch):
    monkeypatch.setattr(N, "_verdict", lambda *a, **k: 1 / 0)
    answer = "Nvidia is up 99 percent today."
    said, g = speak(answer, facts_for("How is Nvidia doing?"))
    assert said == answer and g.broken


def test_made_up_names(monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "fictional_companies", True)
    f = facts_for("How is Nvidia doing?")
    ok = "Summit Chips is up 2.5 percent today."
    assert speak(ok, f)[0] == ok
    said, g = speak(ok.replace("2.5", "8"), f)
    assert g.fixed == 1 and "up 2.5 percent" in said and "Nvidia" not in said


# ---------------- on a real call ----------------

class Says:
    """A model that does what it is told: a tool call, then these words."""

    def __init__(self, *turns):
        self.turns, self.seen = list(turns), []

    async def stream(self, system, history, run_tool=None):
        self.seen.append([(t.role, t.text) for t in history])
        tool, words = self.turns.pop(0) if self.turns else (None, "Okay.")
        if tool:
            await run_tool(*tool)
        self.left = words.split(" ")
        while self.left:
            yield self.left.pop(0) + " "


@pytest.fixture
def c(on, app):  # noqa: F811
    app.state.llm = Says()
    call = Call(on)
    call.llm = app.state.llm
    yield call


def say(c, app, *turns):
    c.llm.turns = list(turns)
    return c.llm


def events(c, kind):
    return [e for e in SESSIONS[c.sid].events if e["kind"] == kind]


def mover():
    """A stock that clearly moves today, whatever day it is: its name, its move and its price."""
    q = max((MockMarket().quote(x) for x in STOCKS), key=lambda q: abs(q.change_pct))
    return NAMES[q.symbol], clean(f"{q.change_pct:+.1f}%"), clean(f"${q.price:.2f}")


def test_the_caller_never_hears_it(c, app):
    name, move, _ = mover()
    m = say(c, app, (None, f"{name} is up 88 percent today. Amazing! Want the news?"), (None, "Okay."))
    said = ask(c, f"How is {name} doing?")[0]
    assert "88" not in said and "Amazing" not in said and move in said
    assert m.left                                                               # it doesn't wait for the rest of the lie
    assert events(c, "numbers")[-1]["detail"] == {"checked": 1, "fixed": 1, "turn": 1}
    assert ask(c, "Say that again")[0] == said                                  # the corrected one
    ask(c, "Thanks, tell me more")
    assert "88" not in str(m.seen[-1]) and move in str(m.seen[-1])              # and the model is told what was said


def test_a_good_answer_is_untouched(c, app):
    name, move, price = mover()
    answer = f"In simulated data, {name} is at {price}, {move} today. Want the news?"
    say(c, app, (None, answer))
    assert ask(c, f"How is {name} doing?")[0] == answer
    assert events(c, "numbers")[-1]["detail"] == {"checked": 2, "fixed": 0, "turn": 1}


def test_a_wrong_read_back_is_said_right_and_saves_the_right_one(c, app):
    say(c, app, (("propose_alert", {"symbol": "TSLA", "direction": "down", "threshold_pct": 5}),
                 "I can alert you when Tesla falls 15 percent. Should I save that?"))
    said = ask(c, "Alert me if Tesla drops 5 percent")[0]
    assert "15" not in said and "Tesla falls 5 percent or more in a day" in said and said.endswith("Should I do that?")
    assert ask(c, "Yes")[0].startswith("Done, saved for when Tesla falls 5 percent")
    uid = SESSIONS[c.sid].user_id
    assert [(a["symbol"], a["threshold_pct"]) for a in c.ws.portal.call(db.list_alerts, uid)] == [("TSLA", 5.0)]


def test_the_wrong_stock_is_read_back(c, app):
    say(c, app, (("propose_alert", {"symbol": "TSLA", "direction": "down", "threshold_pct": 5}),
                 "I can alert you when Apple falls 5 percent. Should I save that?"))
    said = ask(c, "Alert me if Tesla drops 5 percent")[0]
    assert "Let me say it in full" in said and "Tesla falls 5 percent" in said


def test_after_show_me_the_demo_number_is_the_right_one(c, app):
    say(c, app, (None, "Nvidia is down 6.2 percent today, much more than the market."))
    ask(c, "Show me")
    read(c.ws)                                                                  # the alert itself, after the ring
    assert ask(c, "How is Nvidia doing?")[0].startswith("Nvidia is down 6.2 percent today")


def test_what_the_page_says():
    from app import behind
    assert behind.words("numbers", {"checked": 2, "fixed": 0}) == "Checked 2 numbers against the data before saying them"
    assert behind.words("numbers", {"checked": 1, "fixed": 1}) == "A number didn't match the data: you heard the right one instead"


def test_every_stock_every_day():
    """What the server says instead passes its own check, for every stock, for a month."""
    for d in range(1, 29):
        mk = market(f"2026-02-{d:02d}")
        f = N.Facts(lambda: {}, mk)
        for s in (*STOCKS, "SPY", "QQQ"):
            said = clean(N.truth(f, s))
            assert speak(said, f, recent=())[1].fixed == 0, said
            assert NAMES[s].split()[0] in said or s in ("SPY", "QQQ")


def test_after_the_pin_it_still_knows_what_the_tools_said(on, app, monkeypatch):  # noqa: F811
    """Found by the full-call test: becoming the owner made it forget, and right numbers were held back."""
    from app.config import get_settings
    from tests.test_verified_guests import OWNER
    monkeypatch.setattr(get_settings(), "owner_pin", "4821")
    app.state.llm = Says()
    o = Call(on, frm=OWNER)
    o.llm = app.state.llm
    assert "PIN accepted" in o.keys("4821")
    w = MockMarket().week("TSLA")
    answer = clean(f"Tesla is {w['week_change_pct']:+.1f}% over the last five sessions.")
    say(o, app, (("get_week", {"symbol": "TSLA"}), answer))
    assert ask(o, "How is that one lately?")[0] == answer


@pytest.mark.parametrize("name,args", [("get_week", {"symbol": "META"}), ("get_usual_moves", {"symbol": "AMD", "threshold_pct": 4}), ("get_portfolio", {}),
                                       ("what_if", {"change_pct": 20}), ("compare_stocks", {"symbol_a": "META", "symbol_b": "JPM"}), ("get_market_overview", {}),
                                       ("get_day", {"symbol": "AMZN"}), ("get_market_context", {"symbol": "JPM"}), ("get_quote", {"symbol": "QQQ"})])
def test_every_number_a_tool_returns_may_be_said(name, args, client):
    """Whatever a tool gives, a plain sentence with that number passes, for every tool with numbers."""
    async def go():
        uid = await db.guest_user("CA" + "f" * 32)
        await db.run(lambda c: c.execute("INSERT OR REPLACE INTO holdings (user_id, symbol, shares, created_at, updated_at) VALUES (?, 'AAPL', 7, 1, 1)", (uid,)))
        f = N.Facts(lambda: {})
        return f, await tools.run_tool(ToolContext(uid, "CA", lambda: 1, facts=f), name, args)
    f, result = asyncio.run(go())
    assert "error" not in result, result
    n = 0

    def walk(x):
        nonlocal n
        for k, v in x.items() if isinstance(x, dict) else [("", y) for y in x]:
            if isinstance(v, (dict, list)):
                walk(v)
            elif isinstance(v, (int, float)) and ("pct" in k or "usd" in k or k == "close"):
                n += 1
                said = clean(f"That number is {abs(v):.2f} dollars." if "usd" in k or k == "close" else f"That number is {abs(v):.1f}%.")
                assert speak(said, f, recent=())[0] == said, (k, v)
    walk(result)
    assert n


@pytest.mark.parametrize("said", ["Nvidia got cut in half.", "Nvidia is down like 40.", "Nvidia's at 40.", "Nvidia hit a record high.", "Nvidia is at its lowest ever.", "Nvidia plunged 40 today.",
                                  "Nvidia is off by roughly a quarter.", "Trading in Nvidia was halted.", "Nvidia is at an all-time low."])
def test_claims_in_loose_words(on, app, said):  # noqa: F811
    app.state.llm = FakeLLM([w + " " for w in said.split()])
    c = Call(on)
    a = c.say("How is Nvidia doing?")
    c.end()
    assert " ".join(a.split()) != said and "percent today" in a


@pytest.mark.parametrize("said", ["I cut the story short in the demo.", "Do you want your record of alerts?", "Trading is quiet today.", "I'd like to know which stock you mean."])
def test_and_loose_words_that_claim_nothing(on, app, said):  # noqa: F811
    app.state.llm = FakeLLM([w + " " for w in said.split()])
    c = Call(on)
    a = c.say("Hello there")
    c.end()
    assert " ".join(a.split()) == said
