"""Lines the server says itself, without the model (saved, cancelled, PIN, goodbye), so they
stay exact. Calls are English only."""
LINES = {
    "fallback": "Sorry, I'm having trouble right now. Could you say that again?",
    "goodbye": "I need to wrap up this call now. Thanks for trying StockLens Voice. Goodbye!",
    "goodbye_caller": "Thanks for calling StockLens Voice. Goodbye!",
    "slow_1": "One moment.",
    "slow_2": "Still checking.",
    "still_there": "Are you still there?",
    "still_there_unsaved": "Are you still there? I haven't saved that change.",
    "goodbye_voicemail": "Goodbye.",
    "goodbye_silence": "I can't hear anyone, so I'll let you go. Call back any time. Goodbye!",
    "expired": "Sorry, that request timed out. Want me to set it up again?",
    "alert_limit_reached": "You already have five alerts. Want to delete one first?",
    "watch_limit_reached": "Your watchlist already has ten stocks. Want to remove one first?",
    "holding_limit_reached": "You already have ten demo holdings. Want to remove one first?",
    "not_found": "That alert is already gone.",
    "cancelled": "Okay, I won't make that change. Anything else?",
    "change_failed": "Sorry, I couldn't make that change.",
    "safe_words": "Your safe words are {words}.",
    "safe_words_offer": "To check that it's really me, ask for your safe words.",
    "safe_words_learn": "Your safe words are {words}. I'll say them on every alert call, so you know it's really me.",
    "safe_words_proof": ("Your safe words are {words}. If a caller doesn't know them, hang up. I never ask for money, a "
                         "password or a card number."),
    "safe_words_new": "Done. Your new safe words are {words}. I'll say them on every alert call.",
    "safe_words_not_here": ("I say your safe words only on calls I place to you, because anyone can fake a caller ID. "
                            "I never ask for money, a password or a card number."),
    "cut_off": "Sorry, we got cut off for a moment. What would you like to know?",
    "cut_off_stock": "Sorry, we got cut off for a moment. We were talking about {stocks}. What would you like to know?",
    "lost": "Sorry, the connection was lost, so I have to end this call. Please try again in a minute. Goodbye.",
    "another_ask": "{what} when {stock} {verb} another {pct}, to {price} or {side}. Should I save that?",
    "another_range": "I can do anything between 1 and 50 percent. How far should it move?",
    "call_later": "Okay, I'll call you back in {when}. Goodbye!",
    "call_later_range": "I can call back in anything from 2 minutes to 3 hours. How long should I wait?",
    "call_later_night": "That would be at night where you are, so I can't call then. Would you like to hear it now?",
    "call_later_limit": "I've already used this phone's calls for today, so I can't call back. Would you like to hear it now?",
    "menu": ("Let's use the keypad. Press 1 for the market today, 2 for {stock}, or 3 for an alert if {stock} drops 5 "
             "percent. Or ask me, like this: how is {other} doing?"),
    "too_fast": "If I'm too fast, say: slow down. Here it is again. ",
    "missed_unknown": "I can look back only on calls I place to you, because anyone can fake a caller ID.",
    "missed_none": "{since}, no {other}alert went off.",
    "missed_one": "{since}: your {stock} alert went off, {reached}.",
    "missed_many": "{since}: {n} alerts went off, {reached}: {stocks}.",
    "slower": "Okay, slower.",
    "slower_already": "I'm already speaking as slowly as I can.",
    "slower_cannot": "Sorry, I can't change my speed on this call. I'll keep my sentences short, and you can say: say that again.",
    "normal_speed": "Okay, back to normal speed. What would you like to know?",
    "plain_on": "Okay, simple words from now on. What would you like to know?",
    "plain_off": "Okay, back to normal. What would you like to know?",
    "code_sent": ("I texted a six digit code to this phone. Enter it on your keypad to agree to automated alert calls "
                  "here, at most {per_day} a day for {days} days. You can stop them any time."),
    "code_sent_judge": " If no text comes, press pound to hear the alert on this call.",
    "code_not_sent": "Sorry, I couldn't send a code to this phone. You can still ask about any stock.",
    "code_wait": "I just texted a code to this phone. Please wait a minute before asking for another one.",
    "code_limit": "This phone has asked for too many codes today. Please try again tomorrow.",
    "code_wrong": "That code didn't match. Try again.",
    "code_closed": "That code didn't match, and I can't check any more codes on this call. You can still ask about any stock.",
    "code_ok": ("Your phone is verified. Alerts you save can call you for {days} days, at most {per_day} calls a day. "
                "You have {alerts} set."),
    "opted_out": "Done. I won't call you again, and I deleted your number and its alerts.",
    "how_to_be_called": "To get a real call when it happens, say: call my phone.",
    "no_number": "To get a real call when it happens, call the demo number from your phone.",
    "opted_out_note": "This phone asked not to be called, so I won't call it.",
    "country_note": "Alert calls aren't available in this phone's country yet.",
    "judge_ask": "Welcome. Please type the six digit judge code on your keypad.",
    "judge_wrong": "That judge code didn't match. Try again.",
    "judge_closed": "I can't check any more judge codes on this call. You can still ask about any stock.",
    "judge_ok": ("Thanks. In about a minute you'll hear the whole thing: I'll call you back with an alert. Press 1, and "
                 "I'll text a code to this phone, to check it's yours before any automated call. Or press 2 to just talk."),
    "judge_tips": ("Here are some things to try. Compare Nvidia and AMD. What is an ETF? Alert me if Tesla drops 5 "
                   "percent. You can talk over me at any time. What would you like first?"),
    "judge_here": "Here is the alert on this call instead.",
    "judge_here_no_text": "I couldn't text this phone, so here is the alert on this call instead.",
    "judge_here_no_callback": "Thanks. I can't call this line back, so here is the alert on this call instead.",
    "judge_ready": ("Your phone is verified, and a simulated drop is ready. Hang up now, and I'll call you within about "
                    "30 seconds. On that call, ask why it moved, or just talk over me."),
    "gate": ("Today's public demo calls are used up. If you are a hackathon judge, type your six digit judge code now. "
             "Otherwise, please try again tomorrow."),
    "gate_wrong": "That judge code didn't match. Try again.",
    "gate_closed": "The daily demo limit has been reached. Please try again tomorrow.",
    "pin_locked": "PIN entry is locked for today. You can still ask about any stock.",
    "pin_ok": ("PIN accepted. You're managing your own alerts now, and alerts you save will call your phone. "
               "Which stock are you curious about?"),
    "pin_ok_missed": "PIN accepted. {missed} Want the market comparison?",
    "pin_wrong": "That PIN didn't match. Try again, or just ask about a stock.",
    "pin_closed": ("That PIN didn't match. PIN entry is closed for this call, but you can still ask about any "
                   "stock."),
}


def line(key: str) -> str:
    return LINES[key]
