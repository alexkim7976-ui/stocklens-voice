"""Korean calls. Written before the code.

- A call from a +82 number is in Korean from the greeting on (TwiML language ko-KR, Google voice).
- In an English call, "Korean please" switches to Korean; in a Korean call "영어로" switches back.
  The switch is done by the server with ConversationRelay's 'language' message, not the model.
- Korean yes/no ("네", "아니요") are answered by the server like "yes"/"no", with the same rules.
- Lines the server says itself (saved, cancelled, PIN, goodbye) are in Korean in a Korean call.
- Speech: tickers become Korean company names, "$134.49" -> "134.49달러", "-6.2%" -> "6.2퍼센트 하락".
Outbound alert and briefing calls stay in English for now."""
import asyncio
import json

import pytest

from app import db
from app.agent import confirm
from app.agent.i18n import josa
from app.agent.speech import SpeechFilter, clean
from app.config import get_settings
from app.voice.session import CallSession
from app.voice.twiml import relay_twiml
from tests.conftest import ACCOUNT, post_signed, sign

KR = "+821012345678"


# ---------- speech ----------

def test_korean_speech_normalization():
    assert clean("NVDA는 $134.49예요.", lang="ko") == "엔비디아는 134.49달러예요."
    assert clean("오늘 -6.2% 움직였어요", lang="ko") == "오늘 6.2퍼센트 하락 움직였어요"
    assert clean("+2% 상승, 3%", lang="ko") == "2퍼센트 상승 상승, 3퍼센트"
    assert clean("**AAPL**와 SPY https://x.example", lang="ko") == "애플와 S&P 500 "
    assert clean("NVDA is $134.49") == "Nvidia is 134 dollars and 49 cents"            # English unchanged


def test_streamed_korean_numbers_split_across_chunks():
    f = SpeechFilter(lang="ko")
    out = f.feed("엔비디아는 $13") + f.feed("4.49예요. ") + f.flush()
    assert "134.49달러" in out


def test_josa():
    assert josa("엔비디아", "이/가") == "엔비디아가" and josa("JP모건", "이/가") == "JP모건이"
    assert josa("애플", "을/를") == "애플을" and josa("AMD", "을/를") == "AMD를"
    assert josa("테슬라", "은/는") == "테슬라는"


# ---------- yes / no ----------

@pytest.mark.parametrize("said, want", [
    ("네", "yes"), ("네.", "yes"), ("예, 저장해 주세요", "yes"), ("응 좋아", "yes"), ("네 그렇게 해 주세요", "yes"),
    ("아니요", "no"), ("아니요, 취소해 주세요", "no"), ("취소", "no"), ("됐어요", "no"),
    ("네 그런데 8퍼센트로", None), ("괜찮아요", None), ("애플은요?", None), ("네 아니요", None), ("5퍼센트", None),
])
def test_korean_yes_no(said, want):
    assert confirm.classify(said) == want


def test_korean_consent_for_the_model_path():
    assert confirm.has_consent("네 좋아요") and confirm.has_consent("예, 저장해 주세요")
    assert not confirm.has_consent("네, 애플 알려줘") and not confirm.has_consent("네?")


def test_korean_server_lines():
    p = '{"symbol": "NVDA", "direction": "down", "threshold_pct": 5}'
    assert confirm.describe("create_alert", p, True, lang="ko") == \
        "저장했어요. 엔비디아가 하루에 5퍼센트 이상 떨어지면 전화드릴게요."
    g = confirm.describe("create_alert", p, False, lang="ko")
    assert g.startswith("저장했어요.") and "주인 휴대폰" in g
    price = '{"symbol": "AAPL", "direction": "up", "target_price": 250}'
    assert "애플 가격이 250달러 이상이 되면" in confirm.describe("create_alert", price, True, lang="ko")
    assert confirm.describe("watch_add", '{"symbol": "JPM"}', False, lang="ko") == "JP모건을 관심 종목에 추가했어요."
    assert confirm.reply("cancelled", "ko").startswith("알겠어요")
    assert confirm.reply("cancelled", "en").startswith("Okay, I won't")


# ---------- TwiML and the webhook ----------

def test_twiml_declares_korean_and_can_start_in_it(client):
    en = relay_twiml("Hi", {"mode": "inbound"})
    assert 'language="en-US"' in en and '<Language code="ko-KR"' in en and 'voice="ko-KR-Chirp3-HD-Aoede"' in en
    ko = relay_twiml("안녕하세요", {"mode": "inbound", "lang": "ko"}, lang="ko")
    assert 'language="ko-KR"' in ko and "엔비디아" in ko               # Korean speech hints


def test_korean_can_be_switched_off(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "korean_enabled", False)
    assert "ko-KR" not in relay_twiml("Hi", {"mode": "inbound"})
    twiml = post_signed(client, "/voice/incoming", {"CallSid": "CAkoOff", "AccountSid": ACCOUNT, "From": KR}).text
    assert 'language="en-US"' in twiml


def test_a_korean_number_gets_a_korean_call(client):
    twiml = post_signed(client, "/voice/incoming", {"CallSid": "CAko1", "AccountSid": ACCOUNT, "From": KR}).text
    assert 'language="ko-KR"' in twiml and "안녕하세요" in twiml and 'name="lang" value="ko"' in twiml
    us = post_signed(client, "/voice/incoming", {"CallSid": "CAus1", "AccountSid": ACCOUNT,
                                                 "From": "+12025550177"}).text
    assert 'language="en-US"' in us and "안녕하세요" not in us


# ---------- a Korean call end to end over the WebSocket ----------

class Proposer:
    def __init__(self):
        self.systems = []

    async def stream(self, system, history, run_tool=None):
        self.systems.append(system)
        text = history[-1].text
        if "알림" in text or "alert" in text.lower():
            await run_tool("propose_alert", {"symbol": "NVDA", "direction": "down", "threshold_pct": 5})
            yield "엔비디아가 하루 5% 이상 떨어지면 알려 드릴까요?"
        else:
            yield "NVDA는 $134.49예요."


def reply(ws):
    text = ""
    while True:
        msg = ws.receive_json()
        if msg["type"] == "language":
            continue
        text += msg.get("token", "")
        if msg.get("last"):
            return text


def say(ws, text):
    ws.send_text(json.dumps({"type": "prompt", "voicePrompt": text, "last": True}))
    return reply(ws)


def test_korean_call_saves_an_alert_with_a_korean_yes(client, app):
    app.state.llm = llm = Proposer()
    post_signed(client, "/voice/incoming", {"CallSid": "CAko2", "AccountSid": ACCOUNT, "From": KR})
    with client.websocket_connect("/ws", headers={"x-twilio-signature": sign("wss://example.test/ws", {})}) as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": "CAko2", "accountSid": ACCOUNT,
                                 "customParameters": {"mode": "inbound", "lang": "ko"}}))
        assert say(ws, "엔비디아 어때요?").strip() == "엔비디아는 134.49달러예요."
        assert "?" in say(ws, "엔비디아 5퍼센트 떨어지면 알림 주세요")
        assert say(ws, "네").startswith("저장했어요.")
    assert "한국어" in llm.systems[0] and len(llm.systems) == 2          # the yes didn't go to the model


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


async def _turn(s, text):
    await s.on_prompt(text)
    if s.task:
        await s.task


def test_switching_language_mid_call_is_done_by_the_server():
    async def go():
        sock, llm = Sock(), Echo()
        s = CallSession(sock, "CAswitch", "inbound", llm)
        w = asyncio.create_task(s.writer())
        await _turn(s, "Korean please")
        await asyncio.sleep(0.02)
        after_ko = list(sock.sent)
        await _turn(s, "영어로 해 주세요")
        await asyncio.sleep(0.02)
        w.cancel()
        return s, sock.sent, after_ko, llm

    s, sent, after_ko, llm = asyncio.run(go())
    langs = [p for p in sent if p["type"] == "language"]
    assert langs[0] == {"type": "language", "ttsLanguage": "ko-KR", "transcriptionLanguage": "ko-KR"}
    assert langs[1] == {"type": "language", "ttsLanguage": "en-US", "transcriptionLanguage": "en-US"}
    text_ko = "".join(p.get("token", "") for p in after_ko if p["type"] == "text")
    assert "한국어" in text_ko and s.lang == "en" and llm.asked == []


@pytest.mark.parametrize("said", ["How is the Korean market doing?", "Is Samsung a Korean company?",
                                  "Tell me about Korean stocks please"])
def test_questions_about_korea_are_not_a_language_switch(said):
    async def go():
        llm = Echo()
        s = CallSession(Sock(), "CAnoswitch", "inbound", llm)
        w = asyncio.create_task(s.writer())
        await _turn(s, said)
        w.cancel()
        return s, llm
    s, llm = asyncio.run(go())
    assert s.lang == "en" and llm.asked == [said]


def test_korean_goodbye_and_fallback():
    from app.agent.i18n import line
    assert line("goodbye", "ko").startswith("이제 통화를 마쳐야 해요")
    assert line("fallback", "en").startswith("Sorry")
