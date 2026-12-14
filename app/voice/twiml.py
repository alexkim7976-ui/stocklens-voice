"""TwiML builders. Always generated with the Twilio SDK so special characters are escaped."""
from twilio.twiml.voice_response import Connect, VoiceResponse

from app.config import get_settings


def relay_twiml(greeting: str, params: dict[str, str]) -> str:
    s = get_settings()
    vr = VoiceResponse()
    connect = Connect(action=f"{s.public_base_url}/voice/ended")
    relay = connect.conversation_relay(
        url=s.ws_url,
        welcome_greeting=greeting,
        language="en-US",
        interruptible="any",          # caller can interrupt with speech or keypad
        welcome_greeting_interruptible="any",
    )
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
