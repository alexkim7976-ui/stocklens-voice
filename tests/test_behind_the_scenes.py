"""N2: on the browser call page, small lines between the captions say what the app is doing: what it looked
up, how fast it answered, that nothing is saved before a yes. A visitor sees them for their own call only.
Fixed words and numbers, never what anyone said, never a code. Written before the code."""
import asyncio
import json
import re

import pytest

from app import behind, live
from app.agent.llm import FILLER
from app.config import get_settings
from tests.conftest import FakeLLM
from tests.test_live_captions import now_live
from tests.test_verified_guests import OPEN, Call
from tests.test_web_call import token, web  # noqa: F401
from tests.test_web_captions import identity, read


@pytest.fixture(autouse=True)
def tidy(client):
    yield
    for c in list(OPEN):
        c.end()


def start(web, app, chunks=("Nvidia is ", "up 1.2% today.")):  # noqa: F811
    app.state.llm = FakeLLM(list(chunks))
    t = token(web)
    c = Call(web, frm="client:" + identity(t))
    c.key = t.json()["captions"]
    return c


def lines(web, c):  # noqa: F811
    return read(web, c.key).json()["lines"]


def tech(web, c):  # noqa: F811
    return [x["text"] for x in lines(web, c) if x["who"] == "tech"]


def test_one_question_shows_the_lookup_and_the_speed_in_order(web, app):  # noqa: F811
    c = start(web, app)
    c.say("Why did Nvidia move?")
    got = lines(web, c)
    who = [x["who"] for x in got]
    i = who.index("caller")
    assert who[i:] == ["caller", "tech", "tech", "agent"], got
    assert re.fullmatch(r"Looked up the price, the market and the headlines in \d+ ms", got[i + 1]["text"]), got[i + 1]
    assert got[i + 2]["text"].startswith("The answer started ")
    assert got[i + 3]["text"].strip() == "Nvidia is up 1.2 percent today."          # still one line
    c.end()


def test_a_lookup_that_began_while_talking_says_so(web, app):  # noqa: F811
    c = start(web, app)
    c.ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "How is Nvidia", "last": False}))
    c.say("How is Nvidia?")
    assert any("while you were still talking" in t for t in tech(web, c))
    c.end()


def test_nothing_is_saved_before_a_yes(web, app):  # noqa: F811
    c = start(web, app)
    c.say("How is Tesla?")
    c.say("Alert me if it drops another 2 percent")
    assert "Nothing is saved yet: it waits for your yes" in tech(web, c)
    c.say("Yes")
    assert "The server itself heard a clear yes, so it went ahead" in tech(web, c)
    c.say("Alert me if it drops another 3 percent")
    c.say("No")
    assert "The server itself heard a no: nothing was saved" in tech(web, c)
    c.end()


def test_cutting_in_is_explained_and_marks_the_right_line(web, app):  # noqa: F811
    c = start(web, app)
    c.say("How is Nvidia?")
    c.ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "Nvidia is"}))
    c.say("Wait")
    got = lines(web, c)
    cut = [x for x in got if x["cut"]]
    assert len(cut) == 1 and cut[0]["who"] == "agent" and "Nvidia is" in cut[0]["text"]
    assert any(t.startswith("You cut in") for t in tech(web, c))
    c.end()


def test_a_tool_the_model_asks_for(web, app):  # noqa: F811
    c = start(web, app)

    class Model:
        async def stream(self, system, history, run_tool=None):
            yield FILLER
            await run_tool("get_week", {"symbol": "NVDA"})
            yield "Up this week."
    app.state.llm = Model()
    c2 = token(web, "203.0.113.9")
    c.end()
    c = Call(web, frm="client:" + identity(c2))
    c.key = c2.json()["captions"]
    c.say("Hello there")
    got = tech(web, c)
    assert any(re.fullmatch(r"The model asked for the week's prices \(\d+ ms\)", t) for t in got), got
    answers = [x["text"] for x in lines(web, c) if x["who"] == "agent"]
    assert answers[-1].strip().endswith("Up this week.") and len(answers) == 2      # greeting, and ONE answer
    c.end()


def test_the_backup_model_is_mentioned():
    assert "backup model" in behind.words("backup_model", {"turn": 1})


def test_the_backup_model_reports_itself(monkeypatch):
    from app.agent import llm

    class Late(llm.GeminiLLM):
        def __init__(self):
            self._model, self._fallback = "main", "backup"

        async def _open_hedged(self, *a, **k):
            from types import SimpleNamespace as N

            async def rest():
                return
                yield
            part = N(function_call=None, text="Hi", thought=False)
            return "backup", (N(candidates=[N(content=N(parts=[part]), finish_reason=None)]), rest())
    said = []

    async def go():
        llm.ON_BACKUP.set(lambda: said.append(1))
        return [c async for c in Late().stream("s", [llm.Turn("user", "hi")])]
    assert asyncio.run(go()) == ["Hi"] and said == [1]


def test_codes_pins_and_words_never_show(web, app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "judge_code", "730146")
    c = start(web, app)
    c.say("Judge demo")
    c.keys("111111")
    c.say("7 3 0 1 4 6")
    c.say("My unusual sentence about Nvidia")
    text = " ".join(tech(web, c))
    for secret in ("111111", "730146", "7 3 0", "unusual", "Nvidia", "NVDA", "code"):
        assert secret not in text, secret
    c.end()


def test_every_lookup_named_is_a_real_tool_that_only_reads():
    from app.agent.tools import TOOLS, WRITE_TOOLS
    assert set(behind.LOOKUPS) <= set(TOOLS) and not set(behind.LOOKUPS) & set(WRITE_TOOLS)


def test_only_known_kinds_and_plain_numbers_get_through():
    for kind in ("pin", "code", "judge", "safe_words", "connected", "caller_spoke", "ended", "keypad", "opted_out", "x"):
        assert behind.words(kind, {"result": "ok", "answer": "123456"}) is None, kind
    assert behind.words("tool", {"name": "<script>", "ms": 3}) is None                # unknown tool names stay out
    assert behind.words("tool", {"name": "verify_my_phone", "ms": 3}) is None
    assert "script" not in str(behind.words("lookup", {"tools": ["<script>", "get_quote"], "ms": 2, "early": 0}))
    assert behind.words("first_words", {"ms": 1340}) == "The answer started 1.3 s after your words arrived"


def test_owners_dashboard_and_phone_calls_get_none(web, app):  # noqa: F811
    live.start("CAowner", "owner_inbound", "Hi")
    live.tech("CAowner", "something")
    assert "something" not in json.dumps(now_live(web))
    live.end("CAowner")
    live.tech("CAnobody", "something")                                            # a phone caller: no error, no line
    assert "CAnobody" not in live.CALLS


def test_a_tech_line_in_the_middle_does_not_split_the_answer():
    live.CALLS.clear()
    live._EXPECTED["CA1"] = "k"
    live.start_for_page("CA1", "inbound", "Hi")
    live.agent("CA1", 1, "One ")
    live.tech("CA1", "note")
    live.agent("CA1", 1, "two")
    live.tech("CA1", "note 2")
    live.close_line("CA1")
    live.agent("CA1", 2, "three")
    got = live.for_page("k")["lines"]
    assert [(x["who"], x["text"]) for x in got] == [("agent", "Hi"), ("agent", "One two"), ("tech", "note"), ("tech", "note 2"),
                                                    ("agent", "three")]
    live.end("CA1")


def test_the_page_has_a_switch_and_keeps_it_away_from_screen_readers(web):  # noqa: F811
    page = web.get("/call").text
    assert 'id="behind"' in page and "Behind the scenes" in page and 'aria-hidden' in page and "innerHTML" not in page


def test_the_timeline_still_holds_no_words(web, app):  # noqa: F811
    from app.voice.session import SESSIONS
    c = start(web, app)
    c.say("My unusual sentence about Nvidia")
    text = json.dumps(SESSIONS[c.sid].events)
    assert "lookup" in text and "unusual" not in text and "NVDA" not in text
    assert "get_" not in text                         # not even which kind of question it was
    c.end()
