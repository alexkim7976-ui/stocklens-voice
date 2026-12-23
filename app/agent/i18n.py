"""Lines the server says itself, without the model (saved, cancelled, PIN, goodbye), so they
stay exact. Calls are English only."""
LINES = {
    "fallback": "Sorry, I'm having trouble right now. Could you say that again?",
    "goodbye": "I need to wrap up this call now. Thanks for trying StockLens Voice. Goodbye!",
    "goodbye_caller": "Thanks for calling StockLens Voice. Goodbye!",
    "expired": "Sorry, that request timed out. Want me to set it up again?",
    "alert_limit_reached": "You already have five alerts. Want to delete one first?",
    "watch_limit_reached": "Your watchlist already has ten stocks. Want to remove one first?",
    "holding_limit_reached": "You already have ten demo holdings. Want to remove one first?",
    "not_found": "That alert is already gone.",
    "cancelled": "Okay, I won't make that change. Anything else?",
    "change_failed": "Sorry, I couldn't make that change.",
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
