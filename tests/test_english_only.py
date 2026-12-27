"""Calls are English only. Korean support was removed (the Korean text-to-speech sounded poor on
real calls). Written before removing it, so nothing Korean comes back by accident."""
import asyncio
import json

from app import db
from app.agent import confirm
from app.config import Settings
from app.voice.session import CallSession
from app.voice.twiml import relay_twiml
from tests.conftest import ACCOUNT, post_signed

KR = "+821012345678"


def test_twiml_declares_no_other_language(client):
    t = relay_twiml("Hi", {"mode": "inbound"})
    assert 'language="en-US"' in t and "ko-KR" not in t and t.count("<Language") == t.count('<Language code="en-US"')


def test_a_korean_number_gets_the_english_call(client):
    twiml = post_signed(client, "/voice/incoming", {"CallSid": "CAen1", "AccountSid": ACCOUNT, "From": KR}).text
    assert 'language="en-US"' in twiml and "Hi, this is StockLens Voice" in twiml
    assert "안녕하세요" not in twiml and 'name="lang"' not in twiml


def test_korean_please_is_just_a_question_for_the_model():
    class Sock:
        def __init__(self):
            self.sent = []

        async def send_json(self, p):
            self.sent.append(p)

    class Echo:
        def __init__(self):
            self.asked = []

        async def stream(self, system, history, run_tool=None):
            self.asked.append(history[-1].text)
            yield "Okay."

    async def go():
        sock, llm = Sock(), Echo()
        s = CallSession(sock, "CAen2", "inbound", llm)
        w = asyncio.create_task(s.writer())
        await s.on_prompt("Korean please")
        await s.task
        await asyncio.sleep(0.02)
        w.cancel()
        return sock.sent, llm

    sent, llm = asyncio.run(go())
    assert llm.asked == ["Korean please"] and all(p["type"] != "language" for p in sent)


def test_korean_words_are_not_server_side_yes_or_no():
    assert confirm.classify("네") is None and confirm.classify("아니요") is None
    assert not confirm.has_consent("네 좋아요")
    assert confirm.classify("yes") == "yes"


def test_no_korean_settings_remain():
    fields = set(Settings.model_fields)
    assert not {f for f in fields if "korean" in f}


def test_config_endpoint_has_no_korean_section(client):
    body = client.get("/admin/config", headers={"Authorization": "Bearer " + "a" * 32}).json()
    assert "korean" not in body
