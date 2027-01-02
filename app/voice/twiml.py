"""TwiML builders. Always generated with the Twilio SDK so special characters are escaped."""
from collections import OrderedDict

from twilio.twiml.voice_response import Connect, Language, VoiceResponse

from app import fiction
from app.config import get_settings
from app.market.mock import NAMES, STOCKS


def stt_hints() -> str:
    """Words the speech recognizer should expect, built from the supported symbols so
    adding a stock to the demo data also improves recognition of its name."""
    if fiction.enabled():
        names = [fiction.NAMES[t] for t in STOCKS]
        return ", ".join([*names, *(n.split()[0] for n in names), "Big 500", "Tech 100", "price alert", "percent"])
    words: list[str] = []
    for t in STOCKS:
        words += [t, NAMES[t]]
    words += ["S and P 500", "Nasdaq", "price alert", "percent"]
    return ", ".join(dict.fromkeys(words))


NOT_CONNECTED: OrderedDict[str, tuple] = OrderedDict()   # call_sid -> how its conversation was asked for


RETRIED: set[str] = set()                                # asked for a second time by /voice/ended


def remember(call_sid: str, greeting: str, params: dict[str, str], greeting_interruptible: str, slow: bool = False) -> None:
    """Until the conversation connects (then ws.py forgets it): if Twilio can't start it, /voice/ended
    asks once more without the newest settings, so a setting Twilio refuses never costs a call."""
    NOT_CONNECTED[call_sid] = (greeting, params, greeting_interruptible, slow)
    while len(NOT_CONNECTED) > 200:
        NOT_CONNECTED.popitem(last=False)


def relay_twiml(greeting: str, params: dict[str, str], greeting_interruptible: str = "any",
                slow: bool = False, basic: bool = False) -> str:
    """greeting_interruptible="none" on outbound calls: people answer with "Hello?",
    which would otherwise cut off the first sentence that says why we called."""
    s = get_settings()
    vr = VoiceResponse()
    connect = Connect(action=f"{s.public_base_url}/voice/ended")
    extra: dict = {"interrupt_sensitivity": s.interrupt_sensitivity}
    if s.ignore_backchannel:
        extra["ignoreBackchannel"] = True       # "uh-huh", "yeah" don't cut the agent off
    if s.echo_prompt_filtering:
        extra["echo_prompt_filtering"] = True   # the agent's own voice via a speakerphone isn't the caller
    if s.partial_prompts:
        extra["partial_prompts"] = True         # words while the caller talks: lookups start early
    # Info messages (see ws.py): who is speaking, for the silence timer, and what was played.
    events = (["speaker-events"] if s.silence_seconds else []) + (["tokens-played"] if s.report_tokens_played else [])
    if events:
        extra["events"] = " ".join(events)
    if slow and s.voice_slow and not basic:
        extra["tts_provider"], extra["voice"] = "ElevenLabs", s.voice_slow
    if s.turn_detection and not basic:
        extra["turn_detection"] = True
        extra["turn_min_silence"] = s.turn_min_silence_ms
    if s.application_reconnect and not basic:
        extra["application_reconnect"] = True
    relay = connect.conversation_relay(
        url=s.ws_url,
        welcome_greeting=greeting,
        language="en-US",
        interruptible="any",          # caller can interrupt with speech or keypad
        welcome_greeting_interruptible=greeting_interruptible,
        hints=stt_hints(),
        **extra,
        dtmf_detection=True,          # keypad: 1 = yes, 2 = no (see CallSession.on_dtmf)
    )
    if s.speech_failover and not basic:
        relay.failover().append(Language(code="en-US"))   # no provider named: Twilio picks its own backup
    for name, value in params.items():  # delivered as customParameters in the setup message
        relay.parameter(name=name, value=value)
    vr.append(connect)
    return str(vr)


def ask_for_code(text: str) -> str:
    """Six keypad digits, without starting a conversation (or its cost)."""
    vr = VoiceResponse()
    gather = vr.gather(input="dtmf", num_digits=6, timeout=8, method="POST",
                       action=f"{get_settings().public_base_url}/voice/judge-gate")
    gather.say(text)
    vr.say("Goodbye.")
    vr.hangup()
    return str(vr)


def say_and_hangup(text: str) -> str:
    vr = VoiceResponse()
    vr.say(text)
    vr.hangup()
    return str(vr)


def wait_and_retry(text: str, path: str) -> str:
    """Once more, a moment later, with the caller still on the line."""
    vr = VoiceResponse()
    vr.say(text)
    vr.pause(length=2)
    vr.redirect(f"{get_settings().public_base_url}{path}", method="POST")
    return str(vr)


def hangup() -> str:
    vr = VoiceResponse()
    vr.hangup()
    return str(vr)
