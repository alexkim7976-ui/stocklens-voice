"""Server-side handling of the caller's answer to a pending proposal.

Saving an alert is the one step that must be reliable, so a short, clear "yes" or
"no" is handled here without asking the model. Anything longer or with new
details ("yes but make it 8 percent") goes to the model as usual.
"""
import json
import re

YES = {"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "correct", "right", "please",
       "yes please", "sure thing", "go ahead", "do it", "save it", "please do", "sounds good",
       "that's right", "thats right", "yes save it", "yes do it", "yes go ahead", "ok save it",
       "okay save it", "yes delete it", "delete it", "yes thanks", "yes thank you", "absolutely",
       "of course", "confirm", "confirmed", "yes that's right"}
NO = {"no", "nope", "nah", "no thanks", "no thank you", "don't", "dont", "cancel", "cancel it",
      "never mind", "nevermind", "not now", "don't save it", "dont save it", "no don't",
      "no cancel", "forget it", "stop"}


def classify(text: str) -> str | None:
    t = re.sub(r"[^a-z' ]", " ", text.lower())
    t = re.sub(r"\s+", " ", t).strip()
    if not t or len(t.split()) > 5 or re.search(r"\d", text):
        return None
    if t in YES:
        return "yes"
    if t in NO:
        return "no"
    return None


_AFFIRM_WORDS = {"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "correct", "confirm", "confirmed",
                 "absolutely", "please"}
_AFFIRM_PHRASES = ("go ahead", "do it", "save it", "delete it", "please do", "sounds good", "of course",
                   "that's right", "thats right")
# Words allowed AROUND a yes. Anything else ("tell me about Apple", "if the market recovers",
# "change the direction") means the caller said more than yes, so it is not consent.
_FILLER = {"go", "ahead", "do", "it", "save", "delete", "sounds", "good", "great", "perfect", "fine", "right",
           "that", "that's", "thats", "to", "me", "of", "course", "thanks", "thank", "you", "alright", "all",
           "oh", "um", "uh", "well", "works", "for", "sir", "then"}


def has_consent(text: str | None) -> bool:
    """Is the caller's whole utterance a clear yes? Used when the MODEL asks to confirm,
    so a model that misreads "Sure, tell me about Apple" as agreement can't save anything.
    Every word must be a yes-word or harmless filler, with at least one yes. Questions,
    numbers and negations never count. When in doubt the answer is no, and the model
    asks the caller again."""
    if not text or "?" in text or re.search(r"\d", text):
        return False
    words = re.sub(r"[^a-z' ]", " ", text.lower()).split()
    if not words or len(words) > 8:
        return False
    if any(w not in _AFFIRM_WORDS and w not in _FILLER for w in words):
        return False
    joined = " ".join(words)
    return bool(set(words) & _AFFIRM_WORDS) or any(p in joined for p in _AFFIRM_PHRASES)


def describe(kind: str, payload_json: str, can_call: bool) -> str:
    p = json.loads(payload_json)
    if kind == "create_alert":
        word = {"up": "rises", "down": "falls", "either": "moves"}[p["direction"]]
        cond = f"{p['symbol']} {word} {p['threshold_pct']:g}% or more in a day"
        if can_call:
            return f"Done. I'll call you when {cond}."
        return f"Done, saved for when {cond}. In this demo, only the owner's phone gets alert calls."
    return "Done. I deleted that alert."


def pending_summary(kind: str, payload_json: str) -> str:
    p = json.loads(payload_json)
    if kind == "create_alert":
        return f"create an alert for {p['symbol']} moving {p['direction']} {p['threshold_pct']:g} percent in a day"
    return f"delete alert {p['alert_id']}"


REPLIES = {
    "expired": "Sorry, that request timed out. Want me to set it up again?",
    "alert_limit_reached": "You already have five alerts. Want to delete one first?",
    "not_found": "That alert is already gone.",
    "cancelled": "Okay, I won't make that change. Anything else?",
}
