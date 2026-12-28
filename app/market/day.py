"""How a simulated day went: "quiet until about 10:15, then it fell 4 percent in 20 minutes".

The quoted move of a day never changes while the day goes on (app/market/mock.py), so the move has to be over before
anyone can ask about it. That is why it starts early in the trading day, why clock times are said only from 11 AM in
New York, and why a demo event is told from when it was really set off ("about 20 minutes ago"). Everything is
worked out from the stock and the date, so the same question always gets the same story.
"""
import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.market.mock import NAMES

NEW_YORK = ZoneInfo("America/New_York")
SESSION_MIN = 390            # 9:30 AM to 4 PM
CLOCK_FROM_HOUR = 11         # every move is over by then
FLAT_PCT = 0.7               # less than this in a day is no story
SUDDEN_PCT = 3.0             # this much never happens slowly here
EVENT_MIN, EVENT_SETTLED_MIN = 15, 5     # a demo event: this long, and over this long before the alert


@dataclass(frozen=True)
class Day:
    shape: str               # flat, steady or sudden
    start: int               # minutes after the open
    minutes: int
    move: float              # percent, during those minutes
    points: tuple[tuple[int, float], ...]        # (minutes after the open, percent since yesterday)


def day_path(symbol: str, pct: float, day: str) -> Day:
    h = hashlib.sha256(f"day:{symbol}:{day}".encode()).digest()
    pct = round(pct, 2)
    if abs(pct) < FLAT_PCT or (abs(pct) < SUDDEN_PCT and h[0] % 3 == 0):
        n = 6
        points = tuple((SESSION_MIN * i // n, pct if i == n else round(pct * i / n, 2)) for i in range(n + 1))
        return Day("flat" if abs(pct) < FLAT_PCT else "steady", 0, SESSION_MIN, pct, points)
    start, minutes = 15 + 5 * (h[1] % 9), 10 + 5 * (h[2] % 5)
    before = round((h[3] % 41 - 20) / 100, 2)                  # quiet: within 0.2 percent of yesterday
    after = round(pct * (0.9 + (h[4] % 11) / 100), 2)
    move = round(((100 + after) / (100 + before) - 1) * 100, 1)
    return Day("sudden", start, minutes, move, ((0, 0.0), (start, before), (start + minutes, after), (SESSION_MIN, pct)))


def _n(x: float) -> str:
    return f"{abs(x):.1f}".rstrip("0").rstrip(".")


def _ago(minutes: float) -> str:
    m = 5 * round(minutes / 5)
    if m < 55:
        return f"about {m} minutes ago"
    hours = round(m / 60)
    return "about an hour ago" if hours == 1 else f"about {hours} hours ago"


def story(symbol: str, pct: float, now: datetime, asked: str = "any", event_started: float | None = None, day: str | None = None) -> str:
    """One or two sentences for the phone. `asked`: "down", "up" or "any". `event_started`: when a demo event moved
    this stock. `day`: the date the quote is for."""
    name = "the S and P 500" if symbol == "SPY" else "the Nasdaq 100" if symbol == "QQQ" else NAMES[symbol]
    p = day_path(symbol, pct, day or now.strftime("%Y-%m-%d"))
    way = "down" if pct < 0 else "up"
    now_at = f"it's {way} {_n(pct)} percent today" if round(abs(pct), 1) else "it's unchanged"
    lead, subject = "In simulated data, ", name
    if p.shape != "flat" and asked in ("up", "down") and asked != way:
        lead += f"{name} is {way} today, not {asked}. "
        subject = "It"
    if event_started is None and p.shape == "flat":
        return f"{lead}{subject} had no sudden move today. It drifted, and {now_at}."
    fell = "fell" if pct < 0 else "rose"
    if event_started is None and p.shape == "steady":
        sudden = "drop" if pct < 0 else "jump"
        return f"{lead}{subject} {fell} slowly through the day, with no sudden {sudden}, and {now_at}."
    minutes, move = p.minutes, p.move
    if event_started is not None:
        minutes = EVENT_MIN
        move = pct if p.shape != "sudden" else move
        quiet = "until " + _ago(max(0.0, now.timestamp() - event_started) / 60 + EVENT_MIN + EVENT_SETTLED_MIN)
    else:
        local = now.astimezone(NEW_YORK)
        if local.hour >= CLOCK_FROM_HOUR:
            at = local.replace(hour=9, minute=30) + timedelta(minutes=p.start)
            quiet = f"until about {at.hour % 12 or 12}:{at.minute:02d} {'AM' if at.hour < 12 else 'PM'} New York time"
        else:
            quiet = "for about the first hour of the trading day" if p.start >= 55 else f"for the first {p.start} minutes of the trading day"
    return f"{lead}{subject} was quiet {quiet}. Then it {fell} {_n(move)} percent in about {minutes} minutes, and {now_at}."
