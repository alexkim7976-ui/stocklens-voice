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


# Words that may come before or after an answer without changing it ("Um, no thanks", "Do it, thanks").
_SOFT = {"oh", "um", "uh", "well", "actually", "sorry", "thanks", "thank", "you", "hmm"}
# "don't" alone means no, but in a chain it negates what follows ("don't cancel"), so it is
# only accepted as the whole answer.
_CHAIN_YES = {tuple(p.split()) for p in YES}
_CHAIN_NO = {tuple(p.split()) for p in NO} - {("don't",), ("dont",)}
_MAX_CHAIN_WORDS = 8


def _is_chain(words: list[str], phrases: set[tuple[str, ...]]) -> bool:
    """Can `words` be split, left to right, into phrases from the set?"""
    reach = {0}
    for i in range(len(words)):
        if i in reach:
            for n in range(1, 5):
                if tuple(words[i:i + n]) in phrases and i + n <= len(words):
                    reach.add(i + n)
    return len(words) in reach


_HANGUL = re.compile(r"[가-힣]")
KO_YES = {"네", "예", "응", "좋아", "좋아요", "저장", "저장해", "저장해요", "저장해줘", "저장해 주세요", "맞아", "맞아요",
          "그래", "그래요", "부탁해요", "그렇게 해 주세요", "그렇게 해줘", "해 주세요", "네네"}
KO_NO = {"아니", "아니요", "아니오", "아뇨", "취소", "취소해", "취소해요", "취소해줘", "취소해 주세요", "됐어", "됐어요",
         "하지 마", "하지 마세요", "하지마", "싫어요"}
_KO_SOFT = {"음", "어", "저", "그럼", "감사합니다", "고마워요"}
_KO_AFFIRM = {"네", "예", "응", "좋아", "좋아요", "저장", "저장해", "저장해요", "저장해줘", "맞아", "맞아요", "그래", "그래요",
              "부탁해요", "네네"}
_KO_FILLER = {"주세요", "해", "해줘", "해요", "그렇게", "음", "어", "저", "그럼", "감사합니다", "고마워요"}


def _ko_words(text: str) -> list[str]:
    return re.sub(r"[^가-힣a-z0-9 ]", " ", text.lower()).split()


def _classify_ko(text: str) -> str | None:
    if re.search(r"\d", text):
        return None
    words = _ko_words(text)
    while words and words[0] in _KO_SOFT:
        words = words[1:]
    while words and words[-1] in _KO_SOFT:
        words = words[:-1]
    if not words or len(words) > _MAX_CHAIN_WORDS:
        return None
    if _is_chain(words, {tuple(p.split()) for p in KO_YES}):
        return "yes"
    if _is_chain(words, {tuple(p.split()) for p in KO_NO}):
        return "no"
    return None


def classify(text: str) -> str | None:
    """A clear yes or no the server can act on without the model, else None.

    Accepted: one known phrase ("yes", "never mind"), or a chain of known phrases that all
    mean the same thing ("No, never mind", "Yes please, save it"), with soft words like "um"
    or "thanks" around it. Anything with a number, another request, or mixed yes and no goes
    to the model, which can only confirm through the stricter has_consent check."""
    if _HANGUL.search(text or ""):
        return _classify_ko(text)
    t = re.sub(r"[^a-z' ]", " ", text.lower())
    t = re.sub(r"\s+", " ", t).strip()
    if not t or re.search(r"\d", text):
        return None
    words = t.split()
    if len(words) <= 5:
        if t in YES:
            return "yes"
        if t in NO:
            return "no"
    if "?" in text or len(words) > _MAX_CHAIN_WORDS:
        return None
    while words and words[0] in _SOFT:
        words = words[1:]
    while words and words[-1] in _SOFT:
        words = words[:-1]
    if not words:
        return None
    if _is_chain(words, _CHAIN_YES):
        return "yes"
    if _is_chain(words, _CHAIN_NO):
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
    if _HANGUL.search(text):
        words = _ko_words(text)
        return (0 < len(words) <= 8 and all(w in _KO_AFFIRM or w in _KO_FILLER for w in words)
                and any(w in _KO_AFFIRM for w in words))
    words = re.sub(r"[^a-z' ]", " ", text.lower()).split()
    if not words or len(words) > 8:
        return False
    if any(w not in _AFFIRM_WORDS and w not in _FILLER for w in words):
        return False
    joined = " ".join(words)
    return bool(set(words) & _AFFIRM_WORDS) or any(p in joined for p in _AFFIRM_PHRASES)


def _describe_ko(kind: str, p: dict, can_call: bool) -> str:
    from app.agent.i18n import KO_NAMES, josa
    name = KO_NAMES.get(p.get("symbol", ""), p.get("symbol", ""))
    if kind == "create_alert":
        if p.get("target_price") is not None:
            side = "이상" if p["direction"] == "up" else "이하"
            cond = f"{name} 가격이 {p['target_price']:g}달러 {josa(side, '이/가')} 되면"
        else:
            verb = {"up": "오르면", "down": "떨어지면", "either": "움직이면"}[p["direction"]]
            cond = f"{josa(name, '이/가')} 하루에 {p['threshold_pct']:g}퍼센트 이상 {verb}"
        if can_call:
            return f"저장했어요. {cond} 전화드릴게요."
        return f"저장했어요. {cond} 알려 드리는 데모 알림이에요. 이 데모에서는 주인 휴대폰으로만 알림 전화가 가요."
    if kind == "watch_add":
        return f"{josa(name, '을/를')} 관심 종목에 추가했어요."
    if kind == "watch_remove":
        return f"{josa(name, '을/를')} 관심 종목에서 뺐어요."
    return "그 알림을 지웠어요."


def describe(kind: str, payload_json: str, can_call: bool, lang: str = "en") -> str:
    p = json.loads(payload_json)
    if lang == "ko":
        return _describe_ko(kind, p, can_call)
    if kind == "create_alert":
        from app.agent.tools import alert_condition   # tools imports this module
        cond = alert_condition(p).replace("reaches", "rises to")
        if can_call:
            return f"Done. I'll call you when {cond}."
        return f"Done, saved for when {cond}. In this demo, only the owner's phone gets alert calls."
    if kind in ("watch_add", "watch_remove"):
        from app.market.mock import NAMES
        name = NAMES.get(p["symbol"], p["symbol"])
        if kind == "watch_add":
            return f"Done. {name} is on your watchlist."
        return f"Done. I removed {name} from your watchlist."
    return "Done. I deleted that alert."


def pending_summary(kind: str, payload_json: str) -> str:
    p = json.loads(payload_json)
    if kind == "create_alert":
        if p.get("target_price") is not None:
            word = "rising" if p["direction"] == "up" else "falling"
            return f"create an alert for {p['symbol']} {word} to {p['target_price']:.2f} dollars"
        return f"create an alert for {p['symbol']} moving {p['direction']} {p['threshold_pct']:g} percent in a day"
    if kind == "watch_add":
        return f"add {p['symbol']} to the watchlist"
    if kind == "watch_remove":
        return f"remove {p['symbol']} from the watchlist"
    return f"delete alert {p['alert_id']}"


def reply(status: str, lang: str = "en") -> str:
    from app.agent.i18n import LINES, line
    return line(status if status in LINES else "change_failed", lang)


REPLIES = {
    "expired": "Sorry, that request timed out. Want me to set it up again?",
    "alert_limit_reached": "You already have five alerts. Want to delete one first?",
    "watch_limit_reached": "Your watchlist already has ten stocks. Want to remove one first?",
    "not_found": "That alert is already gone.",
    "cancelled": "Okay, I won't make that change. Anything else?",
}
