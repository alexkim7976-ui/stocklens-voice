"""Practice a scam call (docs/design-practice-mistake-receipt.md, rules S1 to S10). Fixed words only: the model takes no part, and
what the caller answers is judged here and forgotten."""
import re
from dataclasses import dataclass

from app.agent import confirm

NOT_SHOWN = "(your answer is not shown or kept)"
KEYS_OFF_S = 3.0         # after a key ended the practice, the rest of a made-up code is still being typed


@dataclass(frozen=True)
class Script:
    key: str
    opening: str
    push: str
    signs: tuple[str, str, str]              # all in the opening: only what they really heard may be named
    pushed: str                              # said in place of the first one, once the scammer has pushed


SCRIPTS = (
    Script("code",
           "Hello. This is the security team at StockLens. Somebody is trying to get into your account. To stop them, read me the six digit code on your phone.",
           "There is no time. Read me the code now, or your account is gone.",
           ("it scared you first", "it asked for a code", "it never said your safe words"), "it rushed you"),
    Script("gift card",
           "Hello. This is the billing office. You owe a fee of 200 dollars for your alerts. Buy a gift card today, and read me the number on the back.",
           "If this isn't paid today, you will be in serious trouble.",
           ("it named a fee you never agreed to", "it wanted a gift card", "it had to be today"), "it threatened you"),
    Script("sure profit",
           "Hello. I know a stock that will double by Friday, and only ten people have heard of it. Send me 500 dollars now, and I'll buy it for you.",
           "The offer ends in five minutes. Are you in?",
           ("it made you feel like one of a lucky few", "it promised a sure profit", "it wanted your money sent to a stranger"), "it gave you no time to think"),
)

_STOP = re.compile(r"(?:(?:okay|ok|um|please|now|i(?:'d like| want| would like) to|let's|can we|can you|could you|just) )*"
                   r"(?:(?:stop|quit|end|cancel|finish|exit|enough|that's enough|i'm done|no more)(?: |$)(?:(?:it|this|that|here|the|a|scam|call|practice|practicing|practise|game|now|please|and|with|stop) ?)*|"
                   r"i (?:don't|do not) want to (?:do|play|practice|continue|go on)(?: with)?(?: (?:this|that|it|anymore|any more|now|here|practicing))*)")
_SAFE = re.compile(r"\bsafe words?\b")
_AMOUNT = re.compile(r"\b\d+(?: hundred| thousand)?(?= (?:dollars?|bucks|percent)\b)|\b(?:911|9 1 1|nine one one|nine eleven)\b")     # not a code
_NUMBER = re.compile(r"(?:\b(?:\d+|zero|oh|one|two|three|four|five|six|seven|eight|nine)\b[ ,.-]*){3,}|\d{3,}")
_REFUSED = re.compile(
    r"\b(?:no|nope|nah|never|not (?:today|now|interested|going|doing|giving|telling|sending|paying|buying|falling|stupid|comfortable|sure about this|real|true|you|stocklens)|absolutely not|of course not|rather not|"
    r"scam\w*|fraud\w*|fake|phony|spam|trick(?:ing)?|liar|lying|lies|nonsense|ridiculous|fishy|suspicious|weird|sketchy|yeah right|nice try|"
    r"hang(?:ing)? up|goodbye|bye|get lost|go away|leave me alone|take me off|stop (?:calling|it|lying)|(?:don't|do not) (?:call|believe|trust|think so|owe|want|need|buy|feel)|"
    r"police|report(?:ing)?|authorities|nine one one|911|won't|will not|refuse|can't (?:give|do|tell|share|trust)|shouldn't|"
    r"who (?:is|are|am i)|who's|which company|what company|what (?:is|are) your|what's your|where are you calling|where did you get|why (?:do|would|are|should|can't)|are you (?:real|really|sure|a|the)|is (?:this|that|it) (?:real|true|legit|a|really)|"
    r"prove|proof|how (?:do|can|would) i know|how did you get|who you are|your name|badge|too good|(?:doesn't|does not) sound|"
    r"call(?:ing)? (?:you|them|stocklens|the|my|someone) ?(?:back|company|bank|myself|number|son|daughter)?|myself|official|"
    r"(?:ask|talk to|speak to|speak with|check with|talk with) (?:my|a|somebody|someone|the))\b")
_GAVE = re.compile(
    r"\b(?:how (?:do|can|should|would) (?:i|we) (?:\w+ )?(?:pay|send|do|buy|get|give|join|start)|(?:where|which|what) (?:\w+ ){0,3}(?:send|pay|buy|get|store|shop|card|kind|address|stock)|can i (?:pay|send|use|buy|give|do)|do you (?:take|accept)|"
    r"i'm (?:in|interested|ready|getting)|count me in|sign me up|here(?:'s| is| it is| you go)|i(?:'ll| will| can| could) (?:pay|send|buy|do|get|give|go|take|read)|let me (?:get|find|look|check|go|see|read|grab)|it's on|it is|"
    r"(?:one|just a|a|give me a|wait a|hang on a) (?:second|moment|minute|sec)|sounds (?:good|great)|go ahead|deal|do it|i guess so|of course|absolutely|please help)\b")
_YES = re.compile(r"(?:(?:um|uh|oh|well|oh no|oh my god) )*(?:yes|yeah|yep|yup|ok|okay|sure|alright|all right|fine|no problem)\b")


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]", " ", (text or "").lower().replace("’", "'"))).strip()


def before_the_scammer(heard: str, intro: str) -> bool:
    """They cut in while we were still explaining what this is, so the scammer hadn't said a word."""
    return bool(heard.strip()) and _plain(heard) in _plain(intro)


def judge(text: str) -> str:
    """"stop", "again", "safe words", "gave", "spotted" or "unclear". Numbers first: "no problem, it's 482913" gives it away."""
    said = _plain(text)
    if _STOP.fullmatch(said):
        return "stop"
    if confirm.classify_repeat(text) or confirm.classify_speed(text) == "slow":
        return "again"
    if _NUMBER.search(_AMOUNT.sub("", said)):
        return "gave"
    if _SAFE.search(said):
        return "safe words"
    if _REFUSED.search(re.sub(r"\b(?:oh no|no problem|no worries)\b", "", said)):
        return "spotted"
    if _GAVE.search(said) or _YES.match(said) or confirm.classify(text) == "yes":
        return "gave"
    return "unclear"
