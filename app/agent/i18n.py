"""Korean support: company names, particles, and the lines the server says itself.

The model writes its own replies in the call's language. These are only the fixed lines the
server speaks without the model (saved, cancelled, PIN, goodbye), so they stay exact."""
KO_NAMES = {
    "AAPL": "애플", "NVDA": "엔비디아", "MSFT": "마이크로소프트", "GOOGL": "알파벳", "AMZN": "아마존",
    "META": "메타", "TSLA": "테슬라", "NFLX": "넷플릭스", "AMD": "AMD", "JPM": "JP모건",
    "SPY": "S&P 500", "QQQ": "나스닥 100",
}


def _has_batchim(word: str) -> bool:
    """Does the word end in a consonant (받침)? Latin letters: only a few end like that when read."""
    last = word.strip()[-1:] if word.strip() else ""
    if "가" <= last <= "힣":
        return (ord(last) - 0xAC00) % 28 != 0
    if last.isdigit():
        return last in "0136789"            # 영, 일, 삼, 육, 칠, 팔, 구
    return last.upper() in "LMNR"           # 엘, 엠, 엔, 알


def josa(word: str, pair: str) -> str:
    """josa("엔비디아", "이/가") -> "엔비디아가"."""
    with_b, without = pair.split("/")
    return word + (with_b if _has_batchim(word) else without)


LINES = {
    "fallback": {"en": "Sorry, I'm having trouble right now. Could you say that again?",
                 "ko": "죄송해요, 잠시 문제가 생겼어요. 다시 한번 말씀해 주시겠어요?"},
    "goodbye": {"en": "I need to wrap up this call now. Thanks for trying StockLens Voice. Goodbye!",
                "ko": "이제 통화를 마쳐야 해요. StockLens Voice를 써 주셔서 감사해요. 안녕히 계세요!"},
    "expired": {"en": "Sorry, that request timed out. Want me to set it up again?",
                "ko": "죄송해요, 요청 시간이 지났어요. 다시 설정해 드릴까요?"},
    "alert_limit_reached": {"en": "You already have five alerts. Want to delete one first?",
                            "ko": "알림이 이미 다섯 개 있어요. 먼저 하나를 지울까요?"},
    "watch_limit_reached": {"en": "Your watchlist already has ten stocks. Want to remove one first?",
                            "ko": "관심 종목이 이미 열 개예요. 먼저 하나를 뺄까요?"},
    "not_found": {"en": "That alert is already gone.", "ko": "그 알림은 이미 없어요."},
    "cancelled": {"en": "Okay, I won't make that change. Anything else?",
                  "ko": "알겠어요, 바꾸지 않을게요. 더 궁금한 거 있으세요?"},
    "change_failed": {"en": "Sorry, I couldn't make that change.", "ko": "죄송해요, 그 변경은 하지 못했어요."},
    "to_korean": {"en": "", "ko": "네, 이제 한국어로 말할게요. 어떤 종목이 궁금하세요?"},
    "to_english": {"en": "Sure, I'll speak English now. Which stock are you curious about?", "ko": ""},
    "pin_locked": {"en": "PIN entry is locked for today. You can still ask about any stock.",
                   "ko": "오늘은 PIN 입력이 잠겼어요. 종목 질문은 계속하실 수 있어요."},
    "pin_ok": {"en": "PIN accepted. You're managing your own alerts now, and alerts you save will call your "
                     "phone. Which stock are you curious about?",
               "ko": "PIN이 확인됐어요. 이제 본인 알림을 관리하실 수 있고, 저장한 알림은 휴대폰으로 전화드려요. "
                     "어떤 종목이 궁금하세요?"},
    "pin_wrong": {"en": "That PIN didn't match. Try again, or just ask about a stock.",
                  "ko": "PIN이 맞지 않아요. 다시 입력하시거나 종목을 물어보세요."},
    "pin_closed": {"en": "That PIN didn't match. PIN entry is closed for this call, but you can still ask about "
                         "any stock.",
                   "ko": "PIN이 맞지 않아요. 이번 통화에서는 PIN 입력이 닫혔지만, 종목 질문은 계속하실 수 있어요."},
}


def line(key: str, lang: str = "en") -> str:
    texts = LINES[key]
    return texts.get(lang) or texts["en"]


KO_SYSTEM_NOTE = (
    "\nLanguage: this call is in Korean. Reply only in natural, polite spoken Korean (한국어, 해요체). Use Korean company "
    "names (엔비디아, 애플, 마이크로소프트, 테슬라...). Write prices like $134.49 and moves like -6.2% exactly as tools "
    "give them; the server reads them out in Korean. Say that the data is simulated (시뮬레이션 데이터). "
    "All the rules above apply unchanged.")
