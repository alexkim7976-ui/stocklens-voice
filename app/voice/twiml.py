"""TwiML builders. Always generated with the Twilio SDK so special characters are escaped."""
from twilio.twiml.voice_response import Connect, VoiceResponse

from app.config import get_settings
from app.market.mock import NAMES, STOCKS


def stt_hints_ko() -> str:
    from app.agent.i18n import KO_NAMES
    return ", ".join([*dict.fromkeys(KO_NAMES.values()), "퍼센트", "달러", "알림", "관심 종목"])


def stt_hints() -> str:
    """Words the speech recognizer should expect, built from the supported symbols so
    adding a stock to the demo data also improves recognition of its name."""
    words: list[str] = []
    for t in STOCKS:
        words += [t, NAMES[t]]
    words += ["S and P 500", "Nasdaq", "price alert", "percent"]
    return ", ".join(dict.fromkeys(words))


def relay_twiml(greeting: str, params: dict[str, str], greeting_interruptible: str = "any",
                lang: str = "en") -> str:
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
    if s.report_tokens_played:
        extra["events"] = "tokens-played"       # Twilio reports what it played (see ws.py: info messages)
    relay = connect.conversation_relay(
        url=s.ws_url,
        welcome_greeting=greeting,
        language="ko-KR" if lang == "ko" else "en-US",
        interruptible="any",          # caller can interrupt with speech or keypad
        welcome_greeting_interruptible=greeting_interruptible,
        hints=stt_hints_ko() if lang == "ko" else stt_hints(),
        **extra,
        dtmf_detection=True,          # keypad: 1 = yes, 2 = no (see CallSession.on_dtmf)
    )
    if s.korean_enabled:
        # Declared so the call can start in Korean or switch to it ('language' message in session.py).
        relay.language(code="ko-KR", tts_provider="google", voice=s.korean_voice, transcription_provider="google")
        if lang == "ko":
            relay.language(code="en-US", tts_provider="google", voice=s.english_voice_for_korean_calls,
                           transcription_provider="google")
    for name, value in params.items():  # delivered as customParameters in the setup message
        relay.parameter(name=name, value=value)
    vr.append(connect)
    return str(vr)


def say_and_hangup(text: str) -> str:
    vr = VoiceResponse()
    vr.say(text)
    vr.hangup()
    return str(vr)


def hangup() -> str:
    vr = VoiceResponse()
    vr.hangup()
    return str(vr)
