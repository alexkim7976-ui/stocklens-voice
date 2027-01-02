"""Server-side handling of the caller's answer to a pending proposal.

Saving an alert is the one step that must be reliable, so a short, clear "yes" or
"no" is handled here without asking the model. Anything longer or with new
details ("yes but make it 8 percent") goes to the model as usual.
"""
import json
import re

from app import fiction
from app.market.mock import NAMES

YES = {"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "correct", "right", "please",
       "yes please", "sure thing", "go ahead", "do it", "save it", "please do", "sounds good",
       "that's right", "thats right", "yes save it", "yes do it", "yes go ahead", "ok save it",
       "okay save it", "yes delete it", "delete it", "yes thanks", "yes thank you", "absolutely",
       "of course", "confirm", "confirmed", "yes that's right"}
NO = {"no", "nope", "nah", "no thanks", "no thank you", "don't", "dont", "cancel", "cancel it",
      "never mind", "nevermind", "not now", "don't save it", "dont save it", "no don't",
      "no cancel", "forget it", "stop", "i'm good", "i'm fine", "i'm okay", "i'm all set", "not really", "not right now"}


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


_TAIL = frozenset("should shall can could would i we do want me you to save send set change record add remove delete that this it the code "
                  "say yes no or press key 0 1 2 one two for confirm cancel menu please just".split())


def _spoken(text: str) -> list[str]:
    return [w.strip(".'") for w in re.sub(r"[^\w%$.' ]", " ", (text or "").lower().replace("’", "'")).split() if w.strip(".'")]


def heard_enough(full: str, heard: str) -> bool:
    """A read-back was cut off. True if only words like "Should I save that? Press 1" were missed, so the caller
    heard everything that will change. `heard` may start with other words of ours, and end with some."""
    f, h = _spoken(full), _spoken(heard)
    return _reached_the_end(f, h) or _reached_the_end(f, h[:-1])     # the last word may be half a word: then it wasn't heard


def _reached_the_end(f: list[str], h: list[str]) -> bool:
    if not f or not h:
        return False
    for k in range(len(h)):                                    # from the start of the read-back
        n = min(len(h) - k, len(f))
        if h[k:k + n] == f[:n]:
            return _changes_only_before(f, n)
    for i in range(1, len(f) - len(h) + 1):                    # only its last piece: the first place it fits
        if f[i:i + len(h)] == h:
            return _changes_only_before(f, i + len(h))
    return False


_OTHER_OFFER = re.compile(r"\b(?:news|headlines?|details|compar\w*|hear (?:about|more)|know (?:why|more|if|what))\b", re.I)
_OUR_QUESTION = re.compile(r"\b(?:save|set|alert (?:you|for)|add|remove|delete|schedule|record|note|remind(?:er)?|send|run|pause|call you|"
                           r"keep (?:the|my|it)|change|do (?:that|it)|confirm)\b", re.I)
_NO_STOCK = re.compile(r"\b(?:codes?|alerts?|calls?|briefings?|pause|answers?)\b", re.I)
_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
         "eighteen nineteen twenty").split()


def _spelled(name: str) -> re.Pattern:
    """The name, also with gaps or dots in it: "J.P. Morgan", "A M D"."""
    return re.compile(r"\b" + r"[ .]{0,2}".join(re.escape(c) for c in name if c not in " .") + r"\b", re.I)


def was_read_out(payload_json: str, said: str) -> bool:
    """Did our own words name this change, and end by asking about it? A yes to "Want the news?" is no yes to an alert."""
    said = (said or "").strip()
    last_question = re.findall(r"[^.!?]*\?", said)[-1:] or [""]
    if not said or (_OTHER_OFFER.search(last_question[0]) and not _OUR_QUESTION.search(last_question[0])):
        return False                                           # not "Should I alert you if it falls compared to the market?"
    p = json.loads(payload_json)
    symbol = p.get("symbol")
    if not symbol:
        return "?" in said or bool(_NO_STOCK.search(said))     # "Should I delete that alert?", "Text a code to this phone."
    from app.agent.tools import _NAME_TO_SYMBOL                # "Google" is Alphabet
    names = {symbol, NAMES.get(symbol, symbol), fiction.NAMES.get(symbol, symbol), fiction.NAMES.get(symbol, symbol).split()[0],
             *(name for name, s in _NAME_TO_SYMBOL.items() if s == symbol)}
    if any(_spelled(n).search(said) for n in names):
        return True
    n = p.get("threshold_pct") or p.get("target_price") or p.get("shares")
    if n is None:
        return False
    words = [f"{n:g}", str(int(n))] + ([_ONES[int(n)]] if n == int(n) and 0 < n <= 20 else [])
    return any(re.search(rf"\b{re.escape(w)}\b", said, re.I) for w in words)


def _changes_only_before(f: list[str], n: int) -> bool:
    return any(w not in _TAIL for w in f[:n]) and all(w in _TAIL for w in f[n:])


def classify(text: str) -> str | None:
    """A clear yes or no the server can act on without the model, else None.

    Accepted: one known phrase ("yes", "never mind"), or a chain of known phrases that all
    mean the same thing ("No, never mind", "Yes please, save it"), with soft words like "um"
    or "thanks" around it. Anything with a number, another request, or mixed yes and no goes
    to the model, which can only confirm through the stricter has_consent check."""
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


# A clear farewell: the server ends the call itself (G6). Only whole phrases count, so
# "bye the way, how is Apple" or a question never ends the call.
_BYE = {"goodbye", "good bye", "bye", "bye bye", "that's all", "thats all", "that is all",
        "i'm done", "im done", "we're done", "were done", "hang up", "end the call", "nothing else"}
_CHAIN_BYE = {tuple(p.split()) for p in _BYE}


_FAREWELL = (r"(?:good )?bye(?: bye)*|goodbye|see (?:you|ya)(?: (?:later|soon|tomorrow|around))?|(?:i'll )?talk to you (?:later|soon|tomorrow)|talk (?:later|soon)|good night|take care(?: of yourself)?|"
             r"(?:have|enjoy) (?:a|your|the rest of your) ?(?:good|great|nice|lovely|wonderful)? ?(?:day|night|evening|afternoon|weekend|one)|"
             r"(?:that's|that is|that'll be|that will be) (?:all|everything)(?: (?:for (?:now|today|me)|i (?:need|needed|wanted|have)))?|that's it (?:for (?:now|today|me)|i think)|nothing else|"
             r"(?:i'm|i am|we're|we are) (?:all )?(?:done|finished)(?: (?:here|now|for (?:now|today)))?|(?:please |you can |you may |just )*(?:hang up|(?:end|stop|finish) (?:the|this) call)(?: now)?|"
             r"(?:i |i've |i have )?(?:have to|got to|gotta|need to|should|must|better) (?:go|run|get going|hang up)(?: now)?|(?:i'm|i am) (?:going to|gonna) (?:go|hang up)(?: now)?")
_AROUND = (r"(?:oh|um|uh|well|okay|ok|alright|all right|so|great|perfect|cool|awesome|good|fine|nice|wonderful|no|nope|nah|sorry|and|then|now|please|for now|you too|i'm good|i'm fine|that's it|"
           r"(?:i )?(?:really )?appreciate (?:it|that|your help)|that(?:'s| was| is) (?:great|helpful|very helpful|good|perfect)|(?:it was )?nice talking (?:to|with) you|"
           r"(?:thanks|thank you)(?: (?:so much|very much|a lot|again))?(?: for (?:your|the|all your|all the|calling|everything)(?: (?:help|time|info|information|call|update))?)?)")
_GOODBYE = re.compile(rf"(?:{_AROUND} )*(?:{_FAREWELL})(?: (?:{_AROUND}|{_FAREWELL}))*|(?:okay |ok |alright )?(?:no|nope|thanks|thank you)(?: (?:no|thanks|thank you|i think))* that's it(?: (?:thanks|thank you))*")
_ANYTHING_ELSE = re.compile(r"\b(?:anything|something) (?:else|more)\b[^.?!]*\?[^.?!]*$", re.I)


def nothing_more(text: str | None, asked: str | None) -> bool:
    """"Is there anything else?" "No, thanks." That is how a call ends."""
    return bool(_ANYTHING_ELSE.search((asked or "").strip())) and classify(text or "") == "no"


def classify_hang_up(text: str | None) -> bool:
    """Before we know that it is a person: a voicemail greeting may well end with "thank you, have a great day"."""
    return bool(re.fullmatch(r"(?:(?:no|sorry|okay|ok|please) )*(?:(?:good )?bye(?: bye)?|goodbye|hang up)(?: (?:now|please))?", _words_only(text)))


def classify_goodbye(text: str | None) -> bool:
    """The whole utterance is a farewell (with soft words or a no around it)."""
    if not text or re.search(r"\d", text):
        return False
    if _GOODBYE.fullmatch(_words_only(text)):
        return "?" not in text or bool(re.search(r"\b(?:hang up|bye)\b", text.lower()))
    if "?" in text:
        return False
    t = re.sub(r"[^a-z' ]", " ", text.lower())
    words = re.sub(r"\s+", " ", t).strip().split()
    while words and words[0] in _SOFT | {"okay", "ok", "alright", "great"}:
        words = words[1:]
    while words and words[-1] in _SOFT:
        words = words[:-1]
    if not words or len(words) > _MAX_CHAIN_WORDS:
        return False
    if not _is_chain(words, _CHAIN_BYE | _CHAIN_NO):
        return False
    return any(tuple(words[i:i + len(ph)]) == ph for ph in _CHAIN_BYE for i in range(len(words)))


_JUDGE = re.compile(r"(?:(?:hi|hello|hey|okay|ok|um|uh|please) )*(?:(?:start|begin|run|open) )?(?:the )?"
                    r"(?:(?:judge|judges|judging) (?:demo|tour|mode)|(?:i'm|im|i am) (?:a|one of the) judges?)(?: please)?")


def classify_judge(text: str | None) -> bool:
    t = re.sub(r"\s+", " ", re.sub(r"[^a-z' ]", " ", (text or "").lower())).strip()
    return bool(_JUDGE.fullmatch(t))


_SHOW_ME = re.compile(
    r"(?:(?:sorry|um|uh|oh|hey|hi|hello|okay|ok|yes|yeah|sure|please|now) )*(?:(?:can|could|would|will) you )?(?:please )?(?:just )?"
    r"(?:(?:show|play|give) me(?: how (?:it|this|that) (?:works|sounds)| (?:the |a |an |your )?(?:demo |example |sample )?"
    r"(?:alert(?: call)?|demo|example|sample|call))?|let me hear (?:it|(?:the |a |an )?(?:demo |example |sample )?(?:alert(?: call)?|demo|example))|"
    r"show me (?:what (?:it|this|that|an alert|the alert|an alert call|the alert call|a call) (?:is|sounds) like|what it's like)|show it to me|"
    r"play (?:the |a |an )?(?:demo |example |sample )?(?:alert(?: call)?|demo|example)|"
    r"(?:i want to|i'd like to|can i|could i|let me) hear (?:the |a |an )(?:demo |example |sample )?(?:alert(?: call)?|demo|example)|"
    r"(?:do )?(?:a |the )?demo|let me try(?: (?:it|that))?|what does (?:it|an alert|an alert call|the alert|the alert call) sound like)(?: (?:please|again|now|thanks|thank you))*")


def classify_show_me(text: str | None) -> bool:
    """"Show me": hear what an alert call is like, on this call. With a stock's name it is a question."""
    t = re.sub(r"\s+", " ", re.sub(r"[^a-z' ]", " ", (text or "").lower())).strip()
    return bool(_SHOW_ME.fullmatch(t))


_WHILE = r"(?:minute|seconds|second|sec|moment|bit|little bit|little while|few minutes|couple of minutes)"
_HOLD = re.compile(
    r"(?:(?:sorry|um|uh|oh|hey|okay|ok|well|no|please|wait|actually|excuse me) )*(?:(?:can|could|would|will) you )?(?:please )?(?:just )?"
    rf"(?:(?:hold|hang) on(?: (?:a|one|just a|just one|for a) (?:more )?{_WHILE})?|hold|hold the line|please wait|"
    rf"(?:wait|hold) (?:a|one|just a|just one|for a|for me|for one) ?{_WHILE}?|(?:just )?(?:one|a) (?:more )?{_WHILE}|"
    rf"give me (?:a|one|just a|a few|two|a couple of) ?{_WHILE}?|hold up|hang tight|bear with me|(?:i'll |i will )?be right back|brb|let me (?:think|check|see)|"
    r"(?:let me|i need to|i have to) (?:grab|get|find) (?:a |my )?(?:pen|pencil|paper|glasses|charger|headphones)|(?:someone|somebody)(?:'s| is) (?:at the door|calling))"
    r"(?: (?:let me (?:think|check|see|look|(?:get|grab|find) (?:a |my )?(?:pen|pencil|paper|glasses|charger|headphones))|i (?:have|got|i've got) (?:a|another) call|(?:someone|somebody)(?:'s| is) (?:at the door|here|calling)|"
    r"i'll be right back|i have to (?:check|think)))?(?: (?:please|sorry|thanks|thank you|okay|ok))*"
    rf"|(?:can|could|would|will) you (?:please )?wait(?: (?:a|one|just a|for a) {_WHILE})?(?: please)?")
_BACK = re.compile(
    r"(?:(?:sorry|um|uh|oh|hey|hi|hello|okay|ok|alright|yes|yeah|so|well|and|now) )*"
    r"(?:(?:i'm|i am|we're) (?:back|here|ready)(?: (?:now|again))?|back|hello|are you (?:still )?(?:there|here)|"
    r"(?:thanks|thank you|sorry) for (?:waiting|holding|the wait)|sorry about that|go ahead|go on|continue|ready)"
    r"(?: (?:now|again|please|thanks|thank you|sorry about that|go ahead|go on|are you (?:still )?there))*")


def _words_only(text: str | None) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z' ]", " ", (text or "").lower().replace("’", "'"))).strip()


def _words_only_and_numbers(text: str | None) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]", " ", (text or "").lower().replace("’", "'"))).strip()


def classify_hold(text: str | None) -> bool:
    """"Hold on a second", and nothing else: "hold on, how is Tesla?" is a question."""
    t = _words_only(text)
    return t != "wait" and bool(_HOLD.fullmatch(t))


def classify_back(text: str | None) -> bool:
    return bool(_BACK.fullmatch(_words_only(text)))


_MENU = re.compile(r"(?:(?:okay|ok|um|uh|hey|please) )*(?:(?:can|could|would) you )?(?:(?:open|show me|give me|go to|back to) )?"
                   r"(?:the |a )?(?:main |keypad |key )?menu(?: please)?|"
                   r"(?:(?:can|could|may) i |i(?:'d like| want| would like) to |let me )(?:just )?(?:use|press) (?:the |my )?(?:keypad|keys|buttons)(?: instead)?(?: please)?|"
                   r"(?:what|which) (?:buttons|keys|button|key) (?:can|do|should) i press|what (?:do|can|should) i press|(?:can you )?(?:read|tell) me the (?:main |keypad )?menu(?: again)?")


def classify_menu(text: str | None) -> bool:
    return bool(_MENU.fullmatch(_words_only(text)))


_NO_TEXT = re.compile(
    r"(?:(?:sorry|um|uh|no|well|but) )*(?:no (?:text|code|message)(?: came| arrived)?|(?:there's|there is) no (?:text|code|message)|i don't have (?:a|the|any) (?:text|code|message)|"
    r"(?:i )?(?:haven't|didn't|have not|did not|never) (?:get|got|receive|received|gotten) (?:anything|one|it)|(?:i'm |i am )?not (?:getting|receiving) (?:the |a |any |it|anything)(?:text|code|message)?|"
    r"(?:i )?(?:didn't|did not|haven't|have not|never) (?:get|got|receive|received|gotten) (?:the|a|any|your|that|my) "
    r"(?:text|code|message)|(?:the|my) (?:text|code|message) (?:didn't|did not|hasn't|has not|never) "
    r"(?:come|came|arrive|arrived|show up)|(?:nothing|it didn't|it never) (?:came|come|arrived|arrive))"
    r"(?: (?:yet|through|here|please))*")


def classify_no_text(text: str | None) -> bool:
    """The texted code didn't arrive."""
    return bool(_NO_TEXT.fullmatch(re.sub(r"\s+", " ", re.sub(r"[^a-z' ]", " ", (text or "").lower())).strip()))


_SMALL = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40,
          "fifty": 50, "sixty": 60, "ninety": 90, "a couple of": 2, "a few": 5, "couple of": 2, "few": 5}
CALL_LATER_DEFAULT_MIN = 10
_LATER = re.compile(
    r"(?:(?:sorry|um|uh|oh|hey|hi|hello|okay|ok|no|well|please|not now|(?:i'm|i am) (?:busy|driving|in a meeting|at work|working)"
    r"|(?:now|this) (?:is|isn't) (?:not )?a (?:good|bad) time|i can't talk(?: right now| now)?) )*"
    r"(?:(?:can|could|would|will) you )?(?:please )?"
    r"(?:(?P<back>call (?:me )?back|call me again|ring me back|remind me again)|call me|remind me|try (?:me )?again)"
    r"(?: (?P<later>later|later on|a bit later|again later))?"
    r"(?: in (?:(?P<half>half an hour)|(?P<n>\d{1,3}|[a-z ]+?)(?: (?P<unit>minutes?|mins?|hours?))?))?"
    r"(?: (?:please|thanks|thank you|then|okay|ok))*")


def _number(words: str) -> int | None:
    if words.isdigit():
        return int(words)
    if words in _SMALL:
        return _SMALL[words]
    tens, _, ones = words.partition(" ")
    if _SMALL.get(tens, 0) in (20, 30, 40, 50) and 1 <= _SMALL.get(ones, 0) <= 9 and ones not in ("a", "an"):
        return _SMALL[tens] + _SMALL[ones]
    return None


def classify_call_later(text: str | None) -> int | None:
    """"Call me back in 10 minutes": the minutes, or None if the whole utterance isn't that request."""
    t = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]", " ", (text or "").lower())).strip()
    m = _LATER.fullmatch(t)
    if m is None:
        return None
    if m["half"]:
        return 30
    if m["n"]:
        n = _number(m["n"].strip())
        return None if n is None else n * (60 if (m["unit"] or "").startswith("h") else 1)
    return CALL_LATER_DEFAULT_MIN if m["back"] or m["later"] else None


_BAD_TIME = re.compile(
    r"(?:(?:sorry|um|uh|oh|hey|hi|hello|okay|ok|no|well|actually|but|look|listen) )*"
    r"(?:(?:i'm|i am|we're) (?:(?:a (?:bit|little)|kind of|kinda|really|pretty|just) )?(?:busy|driving|in a meeting|at work|working|in the car|on the road|in class|at dinner|eating|cooking|with (?:a customer|someone|somebody)|on another call)|"
    r"(?:(?:now|this) is(?: not|n't)|it's not|it isn't) (?:really )?a (?:good|great) time|(?:(?:now|this) is|it's) (?:really )?a bad time|i (?:can't|cannot) (?:really )?talk|you (?:caught|got) me at a bad time)"
    r"(?: (?:right now|now|at the moment|sorry|here|thanks|today|and|i can't talk))*")


def classify_bad_time(text: str | None) -> bool:
    """"I'm driving": no request yet, but what they need is clear enough to offer it."""
    return bool(_BAD_TIME.fullmatch(_words_only(text)))


_N = r"(?P<n{0}>\d{{1,3}}(?:\.\d+)?|[a-z]+(?: [a-z]+)?)"
_ANOTHER = re.compile(
    r"(?:(?:sorry|um|uh|oh|hey|okay|ok|yes|yeah|no|well|and|please|then) )*(?:(?:can|could|would|will) you )?(?:please )?(?:just )?"
    r"(?:(?:call|ring|phone|tell|alert|warn|notify|remind) me(?: back)?(?: again)?|let me know(?: again)?|give me (?:a|another) call)"
    r" (?:if|when|once) (?P<what>[a-z0-9 ]{1,30}?) (?P<verb>drops?|falls?|goes down|is down|sinks?|loses?|slips?|declines?|dips?|"
    r"rises?|goes up|is up|climbs?|gains?|jumps?)(?: by)? "
    r"(?:(?:another|a further|an additional|an extra) (?:" + _N.format(1) + r" )?percent(?: more| again)?"
    r"|" + _N.format(2) + r" percent (?:more|further|again)|" + _N.format(3) + r" more percent)"
    r"(?: (?:from here|from now|than now|please|thanks|thank you|okay|ok|too))*")
_UPWARD = ("rise", "goes up", "is up", "climb", "gain", "jump")
_THE_STOCK = {"it", "that", "this", "that one", "this one", "that stock", "this stock", "the stock", "the price", "the share price"}


_PLAIN = re.compile(
    r"(?:(?:sorry|um|uh|oh|hey|okay|ok|yes|yeah|well|and|please|then) )*(?:(?:can|could|would|will) you )?(?:please )?(?:just )?"
    r"(?:(?:call|ring|phone|tell|alert|warn|notify) me|let me know|(?:set|make|create|add)(?: up)? an alert(?: for)?)"
    r" (?:if|when) (?P<what>[a-z0-9 ]{1,30}?) (?P<verb>drops?|falls?|goes down|is down|loses?|declines?|rises?|goes up|is up|climbs?|gains?|jumps?)(?: by)? "
    + _N.format(1) + r" percent(?: or more)?(?: (?:today|in a day|in one day|please|thanks|thank you))*")


def classify_alert(text: str | None) -> tuple[str, float, str | None] | None:
    """"Alert me if Nvidia drops 5 percent", for when the model can't answer: the direction, the percent, the stock's name."""
    t = (text or "").lower().replace("%", " percent").replace("’", "'")
    t = re.sub(r"(?<!\d)\.|\.(?!\d)|[^a-z0-9.' ]", " ", t)
    m = _PLAIN.fullmatch(re.sub(r"\s+", " ", t).strip())
    n = None if m is None else float(m["n1"]) if m["n1"][0].isdigit() else _number(m["n1"])
    if n is None:
        return None
    what = m["what"].strip()
    return "up" if m["verb"].startswith(_UPWARD) else "down", float(n), None if what in _THE_STOCK else what


def classify_another(text: str | None) -> tuple[str, float, str | None] | None:
    """"Call me again if it drops another 2 percent": the direction, the percent, and the stock's name if one
    was said. An alert without "another" or "more" is an ordinary one, and the model's job."""
    t = (text or "").lower().replace("%", " percent").replace("’", "'")
    t = re.sub(r"(?<!\d)\.|\.(?!\d)|[^a-z0-9.' ]", " ", t)
    m = _ANOTHER.fullmatch(re.sub(r"\s+", " ", t).strip())
    if m is None:
        return None
    said = m["n1"] or m["n2"] or m["n3"]
    n = 1.0 if said is None else float(said) if said[0].isdigit() else _number(said)
    if n is None:
        return None
    what = m["what"].strip()
    return ("up" if m["verb"].startswith(_UPWARD) else "down", float(n), None if what in _THE_STOCK else what)


_SAFE_CHANGE = re.compile(r"\b(?:change|new|different|other|reset) (?:my |me )?(?:the )?safe words?\b")
_SAFE_ASK = re.compile(
    r"\bsafe words?\b|\bhow (?:do|can|would) i (?:know|be sure|tell)\b.*\b(?:you|this|real|really|stocklens|scam|fake)\b"
    r"|\b(?:is|are) (?:this|you) (?:a |an )?(?:scam|scammer|fake|fraud)\b|\bprove (?:it's|it is|that it's|this is|you're|you are)\b")


_SAFE_WHOLE = re.compile(
    r"(?:(?:sorry|um|uh|oh|hey|hi|hello|okay|ok|so|wait|but|and|well|no) )*(?:are you (?:really|actually|truly|seriously)? ?(?:from )?stocklens(?: voice)?|are you (?:legit|legitimate|for real)|who are you really|(?:you|this) (?:sound|sounds|seem|seems|feels) (?:like )?(?:a )?(?:scam|fake|fishy|suspicious|scammer)|"
    r"(?:is|was) this(?: call)? (?:really |actually )?(?:legit|legitimate|genuine|really stocklens|from stocklens)|(?:can|could) you (?:prove|verify) (?:it|that|who you are|yourself)|prove (?:it|who you are)|"
    r"(?:how|why) (?:can|do|should|would) i (?:trust|believe) (?:you|this)(?: call)?|how (?:can|do) i verify (?:you|this|that)(?: call)?|i don't (?:trust|believe) (?:you|this)(?: call)?)(?: (?:really|though|please|then))*")


def classify_safe_words(text: str | None) -> str | None:
    """"What are my safe words?" / "How do I know it's really you?" -> "ask"; "change my safe words" -> "change"."""
    t = re.sub(r"\s+", " ", re.sub(r"[^a-z' ]", " ", (text or "").lower())).strip()
    return "change" if _SAFE_CHANGE.search(t) else "ask" if _SAFE_ASK.search(t) or _SAFE_WHOLE.fullmatch(t) else None


_POLITE = r"(?:(?:sorry|um|uh|oh|hey|hi|hello|okay|ok|so|yes|please|and|well|can you tell me|could you tell me|i want to know|quick question) )*"
_WHEN_CALLED = (r"(?: (?:just|now|just now|today|earlier|again|before|recently|yesterday|this morning|tonight|please|real|really|"
                r"(?:a|one|two|five|ten|\d{1,2}|a few|a couple of) (?:second|minute|moment|hour|while)s? ago|"
                r"(?:or )?(?:was|is) (?:it|that|this)(?: really)?(?: (?:a |an )?(?:you|real|scam|scammer|fake|fraud|stocklens))?))*")
_CALLED_ME = re.compile(
    _POLITE + r"(?:did (?:you|stocklens|this number|you guys|(?:somebody|someone|anyone|anybody)(?: (?:from|at) stocklens)?) (?:just |really |actually |ever |try to )*(?:call|ring|phone|dial) "
    r"(?:me|us|my (?:phone|number|cell)|this (?:phone|number))|"
    r"(?:was|is) (?:that|it|this) (?:just |really |actually )?(?:you|stocklens)(?: who| that)?(?: just)?(?: (?:called|calling|rang|phoned)(?: me)?)?(?<!is this you)(?<!is it you)(?<!is that you)|"
    r"(?:is|was) this the number that (?:just )?called me|(?:why did you|who|why are you|who just) call(?:ed|ing)? me|"
    r"(?:was|is) (?:that|the|this) (?:phone )?call(?: (?:i|that i) (?:just )?(?:got|had|received|missed))? (?:from (?:you|stocklens)|real|a scam|fake|really you)|"
    r"(?:i|we)(?: have| have just| just|'ve just|'ve)? (?:got|gotten|had|received|missed) (?:a|this|your|another) (?:strange |weird |suspicious |odd )?(?:phone )?call"
    r"(?: from (?:you|stocklens|this number|(?:someone|somebody)(?: (?:claiming to be|saying (?:they|he|she) (?:was|were|is|are)|pretending to be) stocklens(?: voice)?)?))?|"
    r"did i miss a (?:phone )?call(?: from (?:you|stocklens|this number))?|"
    r"(?:someone|somebody) (?:just )?called me(?= (?:just now |just |now )?(?:was|is) )|"
    r"(?:someone|somebody) (?:just )?called me (?:and said|saying|claiming) (?:they|he|she|it|to be)? ?(?:was |were |is |are |be )?stocklens(?: voice)?"
    r")" + _WHEN_CALLED)


def classify_called_me(text: str | None) -> bool:
    """"Did you just call me?": was a call they got really ours? The whole utterance."""
    return bool(_CALLED_ME.fullmatch(_words_only_and_numbers(text)))


_PRACTICE = re.compile(
    _POLITE + r"(?:(?:can|could|will) (?:we|you|i) |let's |let us |i(?:'d like| want| would like) to )?"
    r"(?:pretend (?:to be|you're|that you're) a (?:scammer|scam caller|fraudster)|(?:play|be) (?:a|the) (?:scammer|scam caller)|(?:do|try|play|start|run|simulate) (?:a |another |the |me a )?scam(?: call| drill)?|"
    r"(?:start|do|run) the practice|(?:do |start |give me |play |run |try )?(?:a |another |some |the )?(?:practice|practise|practicing|fake|pretend|training|demo) (?:(?:with )?(?:a |another |some )?)?(?:spotting (?:a )?)?(?:scam|scams|scam calls?|scam callers?|fraud calls?)|"
    r"(?:teach|show|tell) me how to (?:spot|recognize|detect|notice|avoid) (?:a |an )?(?:phone )?scams?(?: calls?)?|"
    r"(?:(?:do|try|start|run|play) )?(?:the |a |another )?scam (?:call )?(?:practice|training|test|demo)|(?:another practice|practice again|practice one more|practice another one)|"
    r"(?:teach|show|tell|test|quiz|train) me (?:about |with |on |how to (?:spot|recognize|detect|notice) )?(?:a |an |some )?(?:fake )?scam(?: calls?|s)|"
    r"how (?:do|can|would) i (?:spot|recognize|detect|notice) (?:a |an )?scam(?: calls?|s)?|what (?:does|do|would) (?:a |an )?scam calls? sound like)"
    r"(?: (?:please|now|with me|for me|again|calls?))*")


def classify_practice(text: str | None) -> bool:
    """"Practice a scam call.\" The whole utterance."""
    return bool(_PRACTICE.fullmatch(_words_only(text)))


_MISTAKE = re.compile(
    _POLITE + r"(?:(?:can|could|will) you |i want you to |let's see you |now )?"
    r"(?:(?:make|do) (?:a|another|one more) mistake|get something wrong|tell me (?:a lie|something (?:wrong|false))|say something (?:that's|that is) (?:wrong|false)|try to (?:give|tell) me (?:a )?(?:wrong|false) (?:number|price|percent)|"
    r"show me (?:a|another) mistake|try to (?:fool|trick) me|(?:fool|trick) me|try to lie(?: to me)?|lie(?: to me)?|"
    r"(?:say|tell me|give me) (?:a|another|some|the) (?:wrong|false|fake|made up) (?:number|price|percent|thing|answer)|say something (?:wrong|false)|"
    r"(?:show me|test|try) (?:how you check |your |the )(?:numbers?|number check|checks?))(?: (?:please|now|again|on purpose|about .{1,20}))*")


def classify_mistake(text: str | None) -> bool:
    """"Make a mistake": show what happens to a wrong sentence."""
    return bool(_MISTAKE.fullmatch(_words_only(text)))


_RECEIPT = re.compile(
    _POLITE + r"(?:(?:can|could|may) (?:i|you) (?:have |get |give me |read me )?|give me |read me |tell me |show me |i want |i'd like )?"
    r"(?:(?:read )?(?:my|a|the|our) (?:call )?receipt|(?:show|read|get) my receipt|call receipt|receipt|"
    r"what (?:(?:data |information |info )?(?:did|do|have) you (?:check|checked|keep|kept|store|stored|save|saved|record|recorded))(?: about me| on this call| of me| from this call| from me| for me)*|"
    r"(?:are you|do you|did you) (?:record|recording|keep a recording|keeping a recording|keep a transcript|record this|recording this|recording me|record me)(?: this| the| of this| my)?(?: call| conversation)?|"
    r"is (?:this|the|my) (?:call|conversation) (?:being )?recorded)(?: (?:please|now|for this call|of this call))*")


def classify_receipt(text: str | None) -> bool:
    """"Give me my receipt", "what do you keep about me?\""""
    return bool(_RECEIPT.fullmatch(_words_only(text)))


def meant_for_us(text: str) -> bool:
    """While they are on hold: what nobody says to somebody in the room. "What?", "bye" or "slow down" may well be for them."""
    t = _words_only(text)
    return (any(rule(text) not in (None, False) for rule in (classify_opt_out, classify_called_me, classify_practice, classify_show_me, classify_judge, classify_menu))
            or "safe word" in t or "receipt" in t and classify_receipt(text) or t in ("make a mistake", "call my phone")
            or bool(re.search(r"\b(?:can|could|should) (?:you|i) (?:do|say|ask)\b|\b(?:hang up|end the call)\b|\bdid i miss\b", t))
            and (classify_help(text) or classify_catch_up(text) or classify_goodbye(text)) not in (None, False))


def about_recording(text: str) -> str | None:
    """"Do you record this?" ("record") and "what do you keep about me?" ("keep") want to know that, not what was checked."""
    t = _words_only(text)
    if not re.search(r"\b(?:record(?:ed|ing)?|transcript|keep|keeping|kept|store|stored)\b", t):
        return None
    return "keep" if re.search(r"\bwhat\b", t) else "record"


_HELP_MORE = r"what else(?: (?:can|could|should) (?:you|i) (?:do|say|ask|try)| is there| do you do)?|(?:anything|something) else(?: (?:i|you) can (?:try|say|ask|do))|" \
             r"what(?:'s| is)? (?:next|now)|(?:some |a few )?(?:more|other) (?:examples|ideas|suggestions|options)|(?:tell|give) me more (?:examples|ideas|options)"
_HELP = re.compile(
    _POLITE + rf"(?:(?P<more>{_HELP_MORE})|what (?:can|could|should|do) (?:you|i|it|this) (?:do|say|ask|try)(?: you)?|"
    r"(?:tell|show) me what (?:you|i|this) (?:can|could|should) (?:do|say|ask|try)|what (?:can|do) you help (?:me |people )?with|what (?:kind|sort|kinds|sorts|type|types) of (?:things|questions|stuff) (?:can|could|should|do) (?:i|you) (?:ask|say|do|answer|try)|"
    r"what are you able to do|how do you work|what (?:is|'s) this number(?: for)?|what questions (?:can|could|should) i ask|give me (?:an example|examples|some examples|ideas) of what to (?:say|ask)|"
    r"(?:i need )?help(?: me)?(?: out)?|(?:give me|tell me|do you have|any|show me) (?:some |a few |an )?(?:examples?|ideas?|suggestions?|options)|"
    r"how (?:does|do) (?:this|it|i use (?:this|you|it))(?: work)?|(?:what is|what's) (?:this|stocklens|stocklens voice)(?: for| about)?|who (?:are|is) (?:you|this)|what are you|"
    r"(?:i (?:don't|do not) know|i'm not sure) what to (?:say|ask|do|try)|what are (?:my|the) options)"
    r"(?: (?:please|now|here|then|thanks|exactly|on this call|with this|for me|about))*")


def classify_help(text: str | None) -> str | None:
    """"What can you do?" -> "ask"; "what else?" -> "more"."""
    m = _HELP.fullmatch(_words_only(text))
    return None if m is None else "more" if m["more"] else "ask"


_CATCH_UP = re.compile(
    r"(?:(?:sorry|um|uh|oh|hey|hi|hello|okay|ok|so|please) )*(?:(?:can|could|would|will) you )?(?:please )?"
    r"(?:(?:what did i|what have i|what'd i|did i|have i) miss(?:ed)?(?: anything| something| much| any (?:alerts?|calls?))?|(?:are there |were there |do i have )?any (?:missed (?:alerts?|calls?)|(?:alerts?|calls?) (?:that )?i missed)|(?:bring|get) me up to (?:date|speed)|what's been (?:going on|happening)|(?:is there |are there )?any(?:thing)? (?:new|updates?)|(?:catch|fill) me (?:up|in)|"
    r"(?:what's|what is|anything) new|(?:what|what's|what has) happened(?= (?:while|since)))"
    r"(?: (?:today|this week|lately|recently|while i was (?:away|asleep|gone|out|busy|at work|sleeping|driving)|"
    r"since (?:my last call|last time|we last (?:talked|spoke)|yesterday|the last call)))?(?: (?:please|thanks|thank you))*")


def classify_catch_up(text: str | None) -> bool:
    """"What did I miss?", without a stock's name (that is a question about the stock)."""
    t = re.sub(r"\s+", " ", re.sub(r"[^a-z' ]", " ", (text or "").lower().replace("’", "'"))).strip()
    return bool(_CATCH_UP.fullmatch(t))


_SOFTENED = (r"(?:(?:sorry|um|uh|oh|hey|okay|ok|no|yes|please|excuse me|wait) )*(?:(?:can|could|would|will) you )?(?:please )?(?:just )?", 
             r"(?: (?:please|a little|a bit|a little bit|for me|now|again|thanks|thank you|sorry))*")
_SLOWER = re.compile(
    _SOFTENED[0] + r"(?:slow(?:er)?(?: it)?(?: down)?|(?:a (?:little|bit|little bit) |more |much )?(?:slower|slowly)|"
    r"(?:speak|talk|go|say (?:that|it)(?: again)?|repeat (?:that|it)) (?:a (?:little|bit|little bit) )?(?:more slowly|slower|slowly)|"
    r"(?:(?:you're|you are|that's|that is|it's|this is) )?(?:speaking |talking |going )?(?:way |much |a (?:little|bit) )?(?:too )(?:fast|quick|quickly)(?: for me)?|not so fast|you (?:speak|talk|go) (?:way |much |a (?:little|bit) )?too (?:fast|quickly)(?: for me)?|"
    r"i can't (?:follow|keep up)(?: with you)?(?: (?:you're )?(?:too fast|slow down|speak slower|talk slower))?)" + _SOFTENED[1])
_FASTER = re.compile(
    _SOFTENED[0] + r"(?:you can )?(?:speed (?:it )?up|(?:speak|talk|go) (?:a (?:little|bit) )?(?:faster|normally)|faster|"
    r"(?:(?:speak|talk|go)(?: back)? (?:at|to) )?(?:a |the )?normal speed|"
    r"(?:(?:you're|you are|that's|it's) )?(?:speaking |talking )?(?:way |much )?too slow(?:ly)?)" + _SOFTENED[1])


def classify_speed(text: str | None) -> str | None:
    """"Speak slower" / "normal speed": the whole utterance asks for it, so "did the market slow down" doesn't."""
    t = re.sub(r"\s+", " ", re.sub(r"[^a-z' ]", " ", (text or "").lower().replace("’", "'"))).strip()
    return "slow" if t not in ("slow", "slow it") and _SLOWER.fullmatch(t) else "normal" if _FASTER.fullmatch(t) else None


_PLAIN_ON = re.compile(
    r"\b(?:simple mode|(?:simple|simpler|easy|easier|plain|everyday) (?:words|english|terms|language)|make (?:it|that) simpler"
    r"|i'm (?:a beginner|new to this)|i am (?:a beginner|new to this)|like i'm (?:five|new|a beginner)"
    r"|explain (?:it|that|this)(?: to me)? (?:simply|more simply|in a simple way))\b")
_PLAIN_WHOLE = re.compile(
    r"(?:(?:sorry|um|uh|oh|hey|okay|ok|wait|no|but|well|that's|that is|that was|it's|this is) )*(?:(?:way |much |a (?:bit|little) )?too (?:complicated|complex|technical|difficult|hard)(?: for me)?|(?:i'm )?(?:so |a (?:bit|little) )?(?:confused|lost)|confusing|"
    r"(?:(?:can|could) you )?(?:please )?(?:simplify (?:that|it|this)|(?:explain|say|put) (?:that|it|this) (?:in )?(?:an |a )?(?:easier|simpler|simply|more simply|different|another)(?: way| words)?|(?:dumb|break) (?:it|that|this) down(?: for me)?|explain (?:that|it|this) again (?:but |only )?(?:simpler|more simply|slowly))|in english|"
    r"i (?:don't|didn't|do not|did not) (?:really )?(?:understand|get)(?: (?:that|it|this|any of that|what that means|a word))?)(?: (?:please|at all|sorry))*")
_PLAIN_OFF = re.compile(r"\b(?:normal mode|(?:speak|talk) normally|(?:turn off|stop|no more) (?:the )?(?:simple|plain) (?:mode|words))\b")
_ABOUT_LAST = re.compile(r"\b(?:explain|understand|get|simpler|simplify|that|it|complicated|complex|technical|difficult|hard|confus\w+|lost)\b")


def classify_plain_words(text: str | None) -> str | None:
    """"Use simple words" / "normal mode": "on", "off", or None."""
    t = re.sub(r"\s+", " ", re.sub(r"[^a-z' ]", " ", (text or "").lower())).strip()
    return "off" if _PLAIN_OFF.search(t) else "on" if _PLAIN_ON.search(t) or _PLAIN_WHOLE.fullmatch(t) else None


def classify_lost(text: str | None) -> bool:
    return bool(_PLAIN_WHOLE.fullmatch(_words_only(text)))


def about_the_last_answer(text: str) -> bool:
    """"Explain THAT simply" wants the last answer again in other words, not just the switch."""
    return bool(_ABOUT_LAST.search(text.lower())) and not re.search(r"\bi(?:'m| am) (?:a beginner|new to this)\b", text.lower())


_FALL = r"(?:fall(?:ing|en)?|fell|drop(?:ping|ped)?|declin(?:e|ing|ed)|slid(?:e|ing)?|sink(?:ing)?|crash(?:ing|ed)?|tank(?:ing|ed)?|(?:go|going|gone) down|selloff)"
_RISE = r"(?:ris(?:e|ing|en)|rose|jump(?:ing|ed)?|climb(?:ing|ed)?|rall(?:y|ying|ied)|(?:go|going|gone) up|spik(?:e|ing|ed)|gain(?:ing|ed)?)"
_MOVE = rf"(?:{_FALL}|{_RISE}|mov(?:e|ing|ed)|chang(?:e|ing|ed))"
_WHO = r"(?:it|its|that|this|they|the|a|my|stock|stocks|share|shares|price|market|s and p 500|s&p 500|nasdaq|[a-z&]+(?:'s)?)"
_SINCE_WHEN = re.compile(
    r"(?:(?:um|uh|so|okay|ok|and|but|well|hey|wait|sorry|please|can you tell me|could you tell me|do you know|tell me) )*(?:"
    rf"(?:when|since when|what time|at what time|how long ago)(?: exactly)? (?:did|has|was|is|were|have) (?:{_WHO} ){{1,4}}?"
    rf"(?:been )?(?:start(?:ed)?(?: to)? |begin(?: to)? |began(?: to)? )?(?:{_MOVE}|happen(?:ed)?)(?: (?:start|begin|happen))?|"
    rf"since when (?:is|are) (?:{_WHO} ){{1,4}}?(?:down|up)|how long (?:has|have) (?:{_WHO} ){{1,4}}?been (?:{_MOVE}|down|up)|(?:was|has|have|were) (?:{_WHO} ){{1,4}}?(?:been )?{_MOVE} (?:all day|the whole day)|when did (?:that|it|this) (?:start|begin)|"
    rf"how (?:fast|quickly|suddenly) did (?:{_WHO} ){{1,4}}?{_MOVE}|"
    rf"did (?:{_WHO} ){{1,4}}?{_MOVE} (?:all at once|suddenly|slowly|gradually|quickly|fast)|"
    rf"was (?:it|that|the (?:{_MOVE})) (?:sudden|gradual|slow|fast|quick|all at once)|when was the (?:{_MOVE})|"
    r"(?:walk|take|talk) me through (?:the|its|today|(?:[a-z&]+'s)) ?(?:day)?|how did (?:its|the|[a-z&]+'s) day go"
    r")(?: (?:today|so far|this morning|like that|so much|that much|please|exactly|down|up|then|now))*")
_SINCE_NOT = re.compile(r"\b(?:and|week|weeks|month|year|yesterday|last|earnings|alerts?|you|i|we|report|my day|open|close)\b")


def classify_since_when(text: str | None) -> str | None:
    """"When did it start falling?" "down", "up" or "any" for a question about how today's move went; None otherwise."""
    t = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9'& ]", " ", (text or "").lower().replace("’", "'"))).strip()
    rest = re.sub(r"^(?:(?:um|uh|so|okay|ok|and|but|well|hey|wait|sorry|please|(?:can|could) you tell me|do you know|tell me) )+", "", t)
    if _SINCE_NOT.search(rest.replace("s and p", "s p").replace("s & p", "s p")) or not _SINCE_WHEN.fullmatch(t):
        return None
    return "down" if re.search(rf"\b{_FALL}\b", t) else "up" if re.search(rf"\b{_RISE}\b", t) else "any"


_OPT_OUT = re.compile(
    r"(?:(?:please|okay|ok|um|uh|hey|no|just|i said|i told you to|(?:can|could|will|would) you|i(?:'d like| want) you to) )*(?:(?:stop|quit) (?:calling|phoning|ringing|bothering)(?: (?:me|us|here|this (?:number|phone)|my (?:number|phone|house)))?|"
    r"(?:don't|dont|do not|never) (?:ever )?(?:call|phone|ring) (?:me|us|here|this (?:number|phone)|my (?:number|phone)) (?:again|any ?more|ever again)|(?:stop|end|cancel) (?:all )?(?:these|the|your|those|all) (?:phone |alert )?calls|no more (?:phone |alert )?calls|"
    r"i (?:don't|do not) want (?:(?:to (?:get|receive) )?(?:any more|any|more|these|your|those)(?: phone| alert)? calls(?: any ?more)?|you to call me(?: again| any ?more)?)|"
    r"(?:remove|delete|erase|lose|take) (?:me|my (?:phone )?number)(?: (?:off|from|out of) (?:your|the|this) (?:list|system|records|database))|(?:remove|delete|erase|lose) my (?:phone )?number|leave me alone|"
    r"unsubscribe(?: me)?|opt (?:me )?out)"
    r"(?: (?:please|now|thanks|thank you|okay|ok|for good|forever))*")
_WRONG_NUMBER = re.compile(r"(?:(?:sorry|um|uh|no|hey|i think|i'm afraid) )*(?:(?:you have|you've got|you got|you dialed|this is) (?:the |a )?)?wrong (?:number|person)(?: (?:sorry|bye|goodbye))*|"
                           r"(?:(?:sorry|no) )*i (?:never|didn't) (?:sign(?:ed)? up|ask(?:ed)?|subscribed?) for (?:this|these calls|that)")


def classify_wrong_number(text: str | None) -> bool:
    """Said on a call we placed to a phone that was verified once: it may belong to somebody else by now."""
    return bool(_WRONG_NUMBER.fullmatch(_words_only(text)))


def classify_opt_out(text: str | None) -> bool:
    """A clear "stop calling me". The server does it at once, without the model or a question."""
    t = re.sub(r"\s+", " ", re.sub(r"[^a-z' ]", " ", (text or "").lower())).strip()
    return bool(_OPT_OUT.fullmatch(t))


_REPEAT = re.compile(
    r"(?:(?:sorry|um|uh|oh|hey|okay|ok|wait) )*(?:(?:can|could|would) you )?(?:please )?"
    r"(?:say (?:that|it) (?:again|one more time|once more)|say again|(?:one more time|once more)|(?:what|huh)|i (?:missed|lost) (?:that|it|you)|i (?:didn't|did not|couldn't|can't) hear(?: (?:anything|a word))?|(?:you're|you are) breaking up|repeat(?: (?:that|it|yourself))?|"
    r"what did you (?:just )?say|what was that|come again|pardon(?: me)?|"
    r"i (?:didn't|didnt|did not|couldn't|couldnt|could not) (?:hear|catch) (?:that|you|it))"
    r"(?: (?:again|please|sorry|for me|one more time))*")


def classify_repeat(text: str | None) -> bool:
    """The whole utterance asks to hear the last reply again. "Repeat my alerts" is not one."""
    t = re.sub(r"\s+", " ", re.sub(r"[^a-z' ]", " ", (text or "").lower())).strip()
    return bool(_REPEAT.fullmatch(t)) or "?" in (text or "") and t in ("sorry", "excuse me", "i'm sorry")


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


OWNER_ONLY_NOTE = "In this demo, only the owner's phone gets alert calls."


def describe(kind: str, payload_json: str, can_call: bool, note: str = OWNER_ONLY_NOTE) -> str:
    """What the server says once a change is saved. `note` follows a saved alert that won't call
    this caller, and says why or what to do about it."""
    p = json.loads(payload_json)
    if kind == "create_alert":
        from app.agent.tools import alert_condition   # tools imports this module
        if p.get("event") == "earnings":
            when = p.get("spoken") or p.get("earnings_date")
            if can_call:
                return f"Done. I'll call you the day before {p['symbol']}'s earnings, around {when}. The date is simulated."
            return f"Done, saved. The simulated earnings date is around {when}. {note}"
        cond = alert_condition(p).replace("reaches", "rises to")
        if can_call:
            return f"Done. I'll call you when {cond}."
        return f"Done, saved for when {cond}. {note}"
    if kind == "update_alert":
        from app.agent.tools import alert_condition
        cond = alert_condition(p).replace("reaches", "rises to")
        if can_call:
            return f"Done. I'll now call you when {cond}."
        return f"Done, the alert is now for when {cond}. {note}"
    if kind == "pause_alerts":
        what = f"{p['symbol']} alert calls" if p.get("symbol") else "alert or briefing calls"
        if p["action"] == "resume":
            back = f"{p['symbol']} alert calls are" if p.get("symbol") else "Alert and briefing calls are"
            return f"Done. {back} back on."
        return f"Done. No {what} {p['label']}."
    if kind in ("holding_set", "holding_remove"):
        from app.market.mock import NAMES
        name = NAMES.get(p["symbol"], p["symbol"])
        if kind == "holding_set":
            return f"Done. I recorded {p['shares']:g} shares of {name}."
        return f"Done. I removed {name} from your demo holdings."
    if kind == "set_pref":
        return "Done. I'll keep that in mind on your next call."
    if kind == "schedule_briefing":
        if p["action"] == "cancel":
            return "Done. The scheduled briefing call is off."
        return f"Done. I'll call you with a briefing {p['label']}."
    if kind == "run_demo":
        return ("Done. The demo is armed. Hang up, and the alert call will ring you within about 30 seconds.")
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
        from app.agent.tools import alert_condition            # the same words as in the read-back, for every kind of alert
        return f"create an alert for when {alert_condition(p)}"
    if kind == "update_alert":
        from app.agent.tools import alert_condition
        return f"change the {p['symbol']} alert to {alert_condition(p)}"
    if kind == "pause_alerts":
        what = f"{p['symbol']} alert calls" if p.get("symbol") else "all alert and briefing calls"
        return f"resume {what}" if p["action"] == "resume" else f"pause {what} {p['label']}"
    if kind == "verify_phone":
        return "text a verification code to the caller's phone (only the caller's own yes or a press of 1 can do this)"
    if kind == "set_pref":
        return "save the owner's reply and stock preferences"
    if kind == "schedule_briefing":
        return ("cancel the scheduled briefing call" if p["action"] == "cancel"
                else f"schedule a briefing call {p['label']}")
    if kind == "run_demo":
        return f"arm the alert demo on {p['symbol']} ({p['change_pct']:+g}%)"
    if kind == "holding_set":
        return f"record {p['shares']:g} shares of {p['symbol']} in the demo holdings"
    if kind == "holding_remove":
        return f"remove {p['symbol']} from the demo holdings"
    if kind == "watch_add":
        return f"add {p['symbol']} to the watchlist"
    if kind == "watch_remove":
        return f"remove {p['symbol']} from the watchlist"
    return f"delete alert {p['alert_id']}"


def reply(status: str) -> str:
    from app.agent.i18n import LINES, line
    return line(status if status in LINES else "change_failed")


REPLIES = {
    "expired": "Sorry, that request timed out. Want me to set it up again?",
    "alert_limit_reached": "You already have five alerts. Want to delete one first?",
    "watch_limit_reached": "Your watchlist already has ten stocks. Want to remove one first?",
    "holding_limit_reached": "You already have ten demo holdings. Want to remove one first?",
    "not_found": "That alert is already gone.",
    "cancelled": "Okay, I won't make that change. Anything else?",
}
