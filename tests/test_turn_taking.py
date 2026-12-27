"""N5: people pause in the middle of a sentence. With turnDetection, Twilio decides from what was said, not
only from the silence, whether the caller is finished. Each new switch can be turned off without a code
change, because only a real call proves how it sounds. Written before the code."""
import pytest

from app.config import Settings, get_settings
from app.voice.twiml import relay_twiml


@pytest.fixture(autouse=True)
def fresh():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_on_by_default():
    x = relay_twiml("Hi", {"mode": "inbound"})
    assert 'turnDetection="true"' in x and 'turnMinSilence="300"' in x and "speechTimeout" not in x


def test_it_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(get_settings(), "turn_detection", False)
    x = relay_twiml("Hi", {})
    assert "turnDetection" not in x and "turnMinSilence" not in x


def test_the_pause_can_be_tuned(monkeypatch):
    monkeypatch.setattr(get_settings(), "turn_min_silence_ms", 600)
    assert 'turnMinSilence="600"' in relay_twiml("Hi", {})


@pytest.mark.parametrize("ms", [0, 99, 1701, 5000])
def test_values_twilio_would_refuse_stop_the_start(ms):
    with pytest.raises(Exception, match="TURN_MIN_SILENCE_MS"):
        Settings(turn_min_silence_ms=ms)


def test_the_basic_form_leaves_everything_new_out():
    x = relay_twiml("Hi", {"mode": "inbound"}, basic=True)
    for new in ("turnDetection", "turnMinSilence", "applicationReconnect", "Failover"):
        assert new not in x, new
    assert "<ConversationRelay" in x and 'welcomeGreeting="Hi"' in x and '<Parameter name="mode" value="inbound"' in x


def test_twilios_example_shape():
    """Failover holds only the language, so Twilio picks its own backup voice and speech recognition."""
    x = relay_twiml("Hi", {})
    assert 'applicationReconnect="true"' in x
    assert '<Failover><Language code="en-US" /></Failover>' in x
    assert x.count("<Failover>") == 1


def test_the_other_switches(monkeypatch):
    monkeypatch.setattr(get_settings(), "application_reconnect", False)
    monkeypatch.setattr(get_settings(), "speech_failover", False)
    x = relay_twiml("Hi", {})
    assert "applicationReconnect" not in x and "Failover" not in x


def test_the_example_file_lists_the_switches():
    text = open(".env.example", encoding="utf-8").read()
    for name in ("TURN_DETECTION", "TURN_MIN_SILENCE_MS", "APPLICATION_RECONNECT", "SPEECH_FAILOVER"):
        assert name in text, name
