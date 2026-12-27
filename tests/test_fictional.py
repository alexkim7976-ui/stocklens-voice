"""J3: made-up company names for the demo video (the hackathon rules don't allow other companies'
trademarks in it). With FICTIONAL_COMPANIES on, no real name is heard, shown or sent to the model.
Written before the code."""
import asyncio
import json
import re
import uuid

import pytest

from app import db, mailer
from app.agent.speech import SpeechFilter, clean
from app.config import get_settings
from app.fiction import NAMES as FAKE
from app.fiction import from_fiction, to_fiction
from app.market.mock import NAMES, STOCKS
from app.voice.session import CallSession, resume_greeting
from app.voice.twiml import stt_hints
from app.worker.alert_watcher import alert_greeting
from app.worker.briefing import briefing_greeting

REAL = re.compile(r"\b(" + "|".join([*STOCKS, *(NAMES[s] for s in STOCKS), "Google", "Facebook", "SPY", "QQQ",
                                    "Nasdaq", "S and P", r"S&P"]) + r")\b")


@pytest.fixture
def on(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "fictional_companies", True)


def test_off_by_default_changes_nothing(client):
    assert clean("NVDA is up and AAPL is down") == "Nvidia is up and Apple is down"
    assert to_fiction("Nvidia") == "Nvidia" and from_fiction("Summit Chips") == "Summit Chips"


def test_every_stock_has_a_distinct_two_word_name():
    assert set(FAKE) >= set(STOCKS) | {"SPY", "QQQ"}
    names = [FAKE[s] for s in STOCKS]
    assert len(set(names)) == 10 and len({n.split()[0] for n in names}) == 10


def test_there_and_back(on):
    for s in STOCKS:
        assert to_fiction(s) == to_fiction(NAMES[s]) == FAKE[s] == to_fiction(FAKE[s])
        assert from_fiction(f"How is {FAKE[s]}?") == f"How is {NAMES[s]}?"
        assert from_fiction(f"how is {FAKE[s].split()[0].lower()}?") == f"how is {NAMES[s]}?"   # short form
    assert from_fiction("How is Nvidia?") == "How is Nvidia?"             # the real name still works
    assert not REAL.search(to_fiction("the S and P 500, S&P 500, SPY, Nasdaq 100, Nasdaq and QQQ"))


def test_everything_the_server_says_itself(on):
    alerts = {"alerts": [{"symbol": "NVDA", "kind": "pct", "direction": "down", "threshold_pct": 5,
                          "change_pct": -6.2, "price": 123.0}]}
    for text in (alert_greeting(alerts), resume_greeting(["TSLA", "AAPL"]),
                 briefing_greeting({"hour": 9, "quotes": [{"symbol": "MSFT", "change_pct": 1.0}]}),
                 clean("Done. I'll call you when NVDA falls 3% or more below the S and P 500's move in a day.")):
        assert text and not REAL.search(text), text
    f = SpeechFilter()
    out = "".join(f.feed(c) for c in ["Nvi", "dia is up, and AM", "ZN is down. "]) + f.flush()
    assert out.strip() == f"{FAKE['NVDA']} is up, and {FAKE['AMZN']} is down."


class Spy:
    def __init__(self):
        self.seen, self.results = [], []

    async def stream(self, system, history, run_tool=None):
        self.seen.append(system + json.dumps([h.text for h in history]))
        self.results.append(await run_tool("get_quote", {"symbol": FAKE["TSLA"]}))
        self.results.append(await run_tool("get_news", {"symbol": FAKE["TSLA"]}))
        yield f"{FAKE['TSLA']} is down. Nvidia slipped out."


def test_a_whole_turn_never_shows_a_real_name(on):
    spy, sent = Spy(), []

    class Sock:
        async def send_json(self, m):
            sent.append(m.get("token", ""))

    async def go():
        sid = "CA" + uuid.uuid4().hex
        s = CallSession(Sock(), sid, "inbound", spy, user_id=await db.guest_user(sid))
        w = asyncio.create_task(s.writer())
        await s.on_prompt(f"Compare {FAKE['NVDA']} and {FAKE['AMD']}")
        await s.task
        await s.close()
        await w
        return s
    s = asyncio.run(go())
    assert s.discussed[:2] == ["NVDA", "AMD"]                              # understood
    assert "compare_stocks" in spy.seen[0] and not REAL.search(spy.seen[0])   # prompt, data and history
    assert "error" not in spy.results[0] and not REAL.search(json.dumps(spy.results))
    assert not REAL.search("".join(sent)) and FAKE["NVDA"] in "".join(sent)


def test_pages_hints_and_mail(on, client):
    assert not REAL.search(client.get("/call").text.replace("Google's Gemini", ""))     # who hears the call: a fact
    assert not REAL.search(client.get("/").text)
    page = client.get("/admin/dashboard").text
    assert f'<option value="NVDA">{FAKE["NVDA"]}</option>' in page
    assert not re.search(r">\s*(" + "|".join(STOCKS) + r")\s*<", page)
    assert FAKE["NVDA"] in stt_hints() and not REAL.search(stt_hints())
    text = mailer.summary_text({"mode": "alert", "seconds": 9, "turns": 1, "interrupts": 0, "p50": None,
                                "symbols": ["NVDA"], "changes": ["Saved an alert: NVDA falls 5% or more in a day"]})
    assert not REAL.search(text)


def test_real_index_definitions_are_left_out(on):
    from app.agent.tools import ToolContext, run_tool
    ctx = ToolContext(user_id=1, call_sid="CAf", current_turn=lambda: 1)
    assert asyncio.run(run_tool(ctx, "explain_term", {"term": "nasdaq"}))["error"] == "not_in_glossary"
    assert "explanation" in asyncio.run(run_tool(ctx, "explain_term", {"term": "etf"}))


def test_config_says_so(on, client):
    assert client.get("/admin/config", headers={"Authorization": "Bearer " + "a" * 32}).json()["fictional_companies"] is True


def test_the_page_never_renames_the_company_that_gets_the_words(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "fictional_companies", True)
    t = client.get("/call").text
    assert "Google's Gemini writes the answers" in t and "Nvidia" not in t
