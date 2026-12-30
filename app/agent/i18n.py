"""Lines the server says itself, without the model (saved, cancelled, PIN, goodbye), so they
stay exact. Calls are English only."""
LINES = {
    "fallback": "Sorry, I'm having trouble right now. Could you say that again?",
    "goodbye": "I need to wrap up this call now. Thanks for trying StockLens Voice. Goodbye!",
    "goodbye_caller": "Thanks for calling StockLens Voice. Goodbye!",
    "recap": "Before you go: {saved}. ",
    "recap_more": "{n} more changes are saved too. ",
    "recap_one_more": "1 more change is saved too. ",
    "recap_unsaved": "Your last change wasn't saved. ",
    "slow_1": "One moment.",
    "slow_2": "Still checking.",
    "still_there": "Are you still there?",
    "still_there_keys": "Are you still there? You can also press 0 for a keypad menu.",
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
    "called_this": "Yes, I placed this call. To check that it's really me, say: what are my safe words.",
    "called_yes": ("Yes, I called this phone {when}. My calls say your two safe words. If a caller asked you for money, a password or a card "
                   "number, it wasn't me."),
    "called_no": ("No, I haven't called this phone in the last 24 hours. Someone may be using my name. I never ask for money, a password or a "
                  "card number."),
    "called_unknown": ("I can't tell you that on this call, because anyone can fake a caller ID. A real call from me says your two safe words, "
                       "and never asks for money, a password or a card number."),
    "never_ask": "I never ask for money, a password or a card number. Please don't say any of those on this call.",
    "no_advice": "I can't tell you what to buy or sell, or where a price is headed. I can give you prices, news and alerts.",
    "only_ai": "I'm an AI assistant, and every price here is simulated.",
    "no_contact": "I don't give out web addresses or phone numbers.",
    "ask_safe": "I can't prove a call that way. When I place an alert call, ask me then: what are my safe words.",
    "guide_intro": "I follow stocks for you on the phone, with simulated data. ",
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
    "keys_main": ("Keypad menu. Press 1 for the market today, 2 for a stock, 3 to set an alert, 4 for your alerts, 5 to hear "
                  "what an alert call is like, or 6 to get real calls on your phone. Press 0 for this menu at any time."),
    "keys_main_short": ("Keypad menu. Press 1 for the market today, 2 for a stock, 3 to set an alert, or 4 for your alerts. "
                        "Press 0 for this menu at any time."),
    "keys_stock": "Which stock? ",
    "keys_alert": "An alert for which stock? ",
    "keys_size": ("When should it go off? Press 1 if {stock} drops 3 percent, 2 for 5 percent, or 3 for 10 percent. Press 4 if it "
                  "rises 3 percent, 5 for 5 percent, or 6 for 10 percent."),
    "keys_unknown": "That key isn't in this menu. ",
    "keys_unsaved": "Okay, nothing was saved. ",
    "keys_save": "An alert when {condition}. Press 1 to save it, or 2 to cancel.",
    "in_full": "Let me say it in full first. {summary}. Should I do that?",
    "keys_no_alerts": "You have no alerts yet.",
    "since_when_ask": "Want to compare it with the market?",
    "since_when_ask_market": "Which stock would you like to hear about?",
    "hold": "Okay, take your time. Say: I'm back, when you're ready.",
    "back": "Welcome back.",
    "show_me": "This is what an alert call is like.",
    "show_me_words": "A real call then says two safe words that only you know.",
    "show_me_real": ("Your phone is verified, so you can get a real call. Save an alert, hang up, and I'll call you when it "
                     "goes off. What would you like to know?"),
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
