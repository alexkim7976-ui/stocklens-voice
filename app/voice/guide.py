""""What can you do?": exact words that work, so nobody has to guess how to talk to it. Each suggestion is one phrase
(tests/test_what_can_you_do.py checks that every one of them is understood) and, where it helps, why to try it."""
import re

from app.agent.confirm import (classify_another, classify_call_later, classify_called_me, classify_catch_up, classify_mistake, classify_practice,
                               classify_receipt, classify_safe_words, classify_show_me, classify_since_when, classify_speed)
from app.agent.glossary import asked_term
from app.agent.router import find_symbols
from app.agent.speech import clean
from app.market.mock import NAMES

SAY = {
    "stock": ("How is {stock} doing?", ""),
    "alert": ("Alert me if {alert} drops 5 percent.", ""),
    "show": ("Show me.", "That plays what an alert call is like."),
    "practice": ("Practice a scam call.", "I'll play the scammer, and tell you what gave it away."),
    "mistake": ("Make a mistake.", "You'll hear how a wrong number gets caught."),
    "receipt": ("Give me my receipt.", "That's what I checked and saved on this call."),
    "why": ("Why did {stock} move?", ""),
    "called": ("Did you just call me?", "That checks whether a call was really mine."),
    "phone": ("Call my phone.", "Then alerts ring you for real."),
    "when": ("How did {stock}'s day go?", ""),
    "compare": ("Compare {stock} and {other}.", ""),
    "term": ("What is an ETF?", ""),
    "slow": ("Speak slower.", ""),
    "later": ("Call me back in 10 minutes.", ""),
    "another": ("Call me again if it drops another 2 percent.", ""),
    "missed": ("What did I miss?", ""),
    "safe": ("What are my safe words?", "They prove that it's really me."),
    "demo": ("Run the {stock} demo.", "Then hang up, and I'll call you."),
    "briefing": ("Call me tomorrow at 10.", ""),
}
VISITOR = ("stock", "alert", "show", "practice", "mistake", "why", "called", "phone", "receipt", "when", "compare", "term", "slow")
ON_AN_ALERT = ("why", "later", "another", "when", "missed", "safe", "called", "mistake", "compare", "receipt", "slow")
OWNER = ("stock", "alert", "demo", "why", "missed", "briefing", "practice", "mistake", "when", "compare", "called", "receipt", "slow")
AT_ONCE, TIPS_PER_CALL = 3, 2


def phrase(key: str, stock: str | None = None) -> str:
    """The words to say. `stock`: what this caller talked about last."""
    s = stock if stock in NAMES and stock != "SPY" else None
    return clean(SAY[key][0].format(stock=NAMES[s or "NVDA"], alert=NAMES[s or "TSLA"], other=NAMES["AAPL" if s == "AMD" else "AMD"]))


def step_of(text: str) -> str | None:
    """Which of these the caller has just tried."""
    low = text.lower()
    for key, said in (("practice", classify_practice(text)), ("mistake", classify_mistake(text)), ("receipt", classify_receipt(text)),
                      ("show", classify_show_me(text)), ("called", classify_called_me(text)), ("later", classify_call_later(text) is not None),
                      ("another", classify_another(text)), ("when", classify_since_when(text)), ("missed", classify_catch_up(text)),
                      ("safe", classify_safe_words(text)), ("slow", classify_speed(text)), ("term", asked_term(text)),
                      ("phone", "call my phone" in low), ("demo", re.search(r"\brun the\b.*\bdemo\b", low)),
                      ("briefing", re.search(r"\bcall me (?:tomorrow|today) at\b", low)), ("alert", re.search(r"\b(?:alert|notify|tell) me\b|\blet me know\b", low)),
                      ("compare", re.search(r"\bcompare\b|\bversus\b|\bvs\b", low)), ("why", re.search(r"\bwhy\b|\bnews\b", low)),
                      ("stock", find_symbols(text))):
        if said:
            return key
    return None


def choose(steps: list[str], tried: set[str], offered: set[str], n: int = AT_ONCE) -> list[str]:
    """What is new comes first; when that runs out, what was offered before, then the rest."""
    order = sorted(range(len(steps)), key=lambda i: (steps[i] in tried or steps[i] in offered, steps[i] in tried, i))
    return [steps[i] for i in order[:n]]


def suggestions(keys: list[str], stock: str | None) -> str:
    parts = [" ".join(x for x in (phrase(k, stock), SAY[k][1]) if x) for k in keys]
    return "You can say: " + " Or: ".join(parts)
