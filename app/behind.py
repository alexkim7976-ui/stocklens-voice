"""What the browser call page says about how the app works, while it works: one plain sentence per timeline
event. Only the kinds listed here, and only fixed words and numbers: nothing anyone said, no stock names,
and never that a code or PIN was typed."""

LOOKUPS = {"get_quote": "the price", "get_market_context": "the market", "get_news": "the headlines",
           "get_week": "the week's prices", "compare_stocks": "both stocks", "get_usual_moves": "how much it usually moves",
           "get_day": "how today went", "get_market_overview": "the whole market", "get_earnings": "the earnings date", "list_alerts": "your alerts",
           "list_watchlist": "your watchlist", "get_portfolio": "your demo holdings", "list_alert_history": "past alerts",
           "explain_term": "the term", "what_if": "a what-if calculation"}


def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _ms(d: dict) -> str:
    return f"in {max(1, int(d['ms']))} ms"


def short(kind: str, d: dict) -> str | None:
    """The same for the filmed screen, in a few words: only what a check stopped."""
    if kind == "numbers" and d["fixed"]:
        return "stopped a wrong number"
    return "stopped a broken rule" if kind == "promise" else None


def words(kind: str, d: dict) -> str | None:
    if kind == "lookup":
        what = list(dict.fromkeys(LOOKUPS[t] for t in d["tools"] if t in LOOKUPS))
        if not what:
            return None
        return f"Looked up {_and(what)} " + ("while you were still talking" if d.get("early") else _ms(d))
    if kind == "early_answer":
        return f"The answer was started {d['lead_ms'] / 1000:.1f} s before you had finished"
    if kind == "tool":
        return f"The model asked for {LOOKUPS[d['name']]} ({_ms(d).removeprefix('in ')})" if d["name"] in LOOKUPS else None
    if kind == "first_words":
        if d["ms"] < 100:
            return "The answer started at once"
        return f"The answer started {d['ms'] / 1000:.1f} s after your words arrived"
    if kind == "confirmation":
        return {"committed": "The server itself heard a clear yes, so it went ahead",
                "cancelled": "The server itself heard a no: nothing was saved"}.get(d["status"], "Nothing was saved")
    if kind == "promise":
        return "The answer broke one of my rules, so you heard the rule instead"
    if kind == "numbers":
        if d["fixed"]:
            return "A number didn't match the data: you heard the right one instead"
        return "Checked 1 number against the data before saying it" if d["checked"] == 1 else \
            f"Checked {d['checked']} numbers against the data before saying them"
    if kind == "practice":
        return "Practice: what you say now is not kept, not shown and not sent to the model"
    if kind == "slower":
        return "The voice itself is slower now" if d["on"] else "The voice is back to its normal speed"
    if kind == "plain_words":
        return "Everyday words are on for this call" if d["on"] else "Everyday words are off"
    return {
        "hold": "On hold: what it hears now is ignored and not kept",
        "show_me": "Your demo market changed for you alone, so follow-up questions have the same numbers",
        "since_when": "Worked out from today's simulated prices, without the model",
        "recap": "Read back from what is saved right now, not from the model's memory",
        "catch_up": "Worked out from the saved alerts and today's moves, without the model",
        "menu": "Not understood twice in a row, so it offers the keypad instead of asking again",
        "proposed": "Nothing is saved yet: it waits for your yes",
        "interrupt": "You cut in: the voice stopped, and the model is told only the part you heard",
        "slow": "The model is slow, so the app says something instead of leaving you in silence",
        "backup_model": "The main model was late or down, so the backup model is answering",
        "glossary": "Answered from a checked list, without the model",
        "repeat": "Said again word for word, without the model",
        "reconnected": "The connection dropped and came back: the call went on where it was",
    }.get(kind)
