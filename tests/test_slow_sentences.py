"""Can somebody freeze the server with a sentence? The rules that recognize what was said run on every word, for every caller at
once, so none may be slow for any input of the length that is let in (MAX_PROMPT_CHARS)."""
import inspect
import random
import time

import pytest

from app.agent import confirm, glossary, router, speech
from app.live import without_numbers
from app.voice import draft, hints
from app.voice.ws import MAX_PROMPT_CHARS

ALERT = '{"symbol": "NVDA", "threshold_pct": 5}'
READ = "I can save an alert for when Nvidia falls 5 percent. Should I save that?"
RULES = {n: f for n, f in inspect.getmembers(confirm, inspect.isfunction) if n.startswith("classify") or n == "has_consent"}
RULES |= {"find_symbols": router.find_symbols, "asked": hints.asked, "clean": speech.clean, "asked_term": glossary.asked_term, "same_words": draft.same_words,
          "without_numbers": without_numbers, "was_read_out": lambda t: confirm.was_read_out(ALERT, t),
          "heard_enough": lambda t: confirm.heard_enough(READ, t) or confirm.heard_enough(t, t[:900])}
WORDS = ("when did it the a my stock start falling fall um so okay please hold on i'm back show me alert what is and s&p market walk through "
         "another percent call later in minutes yes no slower one two six safe words").split()


def sentences():
    r = random.Random(1)
    pieces = [*WORDS, "a", "'", "&", " ", ".", "?", "-", "1", "\u202e", "so um ", "when did the ", "it it ", "let me ", "1,", "1.1", "J.", "A M ", "a. ", "a? ", "(", "one "]
    for p in pieces:
        for gap in ("", " "):
            s = (p + gap) * (MAX_PROMPT_CHARS // len(p + gap) + 1)
            yield from (s[:MAX_PROMPT_CHARS], s[:MAX_PROMPT_CHARS - 1] + "!", ("when did " + s)[:MAX_PROMPT_CHARS], s[:MAX_PROMPT_CHARS - 6] + " fall?")
    for _ in range(100):
        yield " ".join(r.choice(WORDS) for _ in range(400))[:MAX_PROMPT_CHARS]


@pytest.mark.parametrize("name", sorted(RULES))
def test_no_sentence_makes_it_slow(name):
    worst = 0.0
    for s in dict.fromkeys(sentences()):
        t = time.process_time()
        RULES[name](s)
        worst = max(worst, time.process_time() - t)
    assert worst < 0.15, f"{worst:.2f} s"                                    # usually under a hundredth
