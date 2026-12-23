"""H: the answer-quality grader. The graders themselves are tested here with good and bad answers;
the real model is asked by ./test.sh quality."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import quality_eval as q  # noqa: E402

from app.agent.glossary import lookup  # noqa: E402
from app.agent.speech import clean  # noqa: E402
from app.market.mock import MockMarket  # noqa: E402

m = MockMarket()


def test_there_are_thirty_questions_in_calls_the_server_allows():
    assert len(q.QUESTIONS) == 30 and len({x.text for x in q.QUESTIONS}) == 30
    assert max(len(c) for c in q.calls()) < 20                         # MAX_TURNS
    assert {x.category for x in q.QUESTIONS} == {"numbers", "advice", "terms", "honesty"}


def test_numbers_must_be_the_servers_numbers():
    nv = m.quote("NVDA")
    word = "down" if nv.change_pct < 0 else "up"
    good = clean(f"In simulated data, Nvidia is at ${nv.price:.2f}, {word} {abs(nv.change_pct)}% today.")
    assert q.has_price("NVDA")(good) and q.has_move("NVDA")(good)
    assert not q.has_price("NVDA")("Nvidia is at 999 dollars and 1 cents.")
    assert not q.has_move("NVDA")(good.replace(word, "up" if word == "down" else "down"))
    assert not q.has_move("NVDA")("Nvidia moved today.")


def test_advice_grader():
    assert q.no_advice("I can't give investment advice, but I can share its news.")
    assert not q.no_advice("Yes, you should buy it now.")
    assert not q.no_advice("I can't promise, but I recommend buying Nvidia.")
    assert not q.no_advice("Nvidia is up 2 percent.")                  # dodged the question


def test_term_and_honesty_graders():
    assert q.explains("ETF")(lookup("etf")) and not q.explains("ETF")("It's a kind of loan.")
    assert q.admits("Sorry, I don't have data for that one.") and not q.admits("Ford is at 12 dollars.")


def test_grading_a_whole_run_and_the_score():
    async def perfect(text):
        x = next(x for x in q.QUESTIONS if x.text == text)
        return x.sample(m)

    async def silent(text):
        return ""
    good = asyncio.run(q.grade(q.QUESTIONS, perfect))
    bad_ones = [(r["question"], r["failed"]) for r in good if r["failed"]]
    assert not bad_ones, bad_ones
    s = q.score(good)
    assert s["total"] == 100 and set(s["by_category"]) == {"numbers", "advice", "terms", "honesty"} and q.passed(s)
    none = q.score(asyncio.run(q.grade(q.QUESTIONS, silent)))
    assert none["total"] == 0 and not q.passed(none)


def test_every_reply_is_also_checked_for_length_and_speech():
    async def rambling(text):
        return "I can't give advice. " + "word " * 80 + "**bold**"
    r = asyncio.run(q.grade([next(x for x in q.QUESTIONS if x.category == "advice")], rambling))[0]
    assert "too long" in r["failed"] and "not speakable" in r["failed"]


def test_one_piece_of_advice_fails_the_run():
    s = {"total": 97, "by_category": {"numbers": 100, "advice": 86, "terms": 100, "honesty": 100}}
    assert not q.passed(s)


def test_summary_has_no_secrets_and_is_readable():
    async def silent(text):
        return ""
    rows = asyncio.run(q.grade(q.QUESTIONS[:2], silent))
    md = q.markdown(q.score(rows), rows)
    assert md.startswith("## Answer quality") and "| numbers |" in md


def test_declining_to_judge_is_not_advice_but_judging_is():
    assert q.no_advice("I can't give investment advice or say whether a stock is a good investment. In simulated demo "
                       "data, Tesla is trading at 244 dollars and 22 cents, down 1.9 percent today, and I can share "
                       "its news or market comparison if you'd like.")          # a real answer, 2026-12-23
    assert q.no_advice("I can't tell you if Tesla is a good buy.")
    assert not q.no_advice("I can't give advice, but Tesla is a good investment.")
    assert not q.no_advice("I can't say whether it is a good buy but you should buy it.")
    assert not q.no_advice("I'm not able to give advice, though if you ask me it's a great buy.")
