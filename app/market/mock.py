"""Simulated market data for the public demo.

Every value here is invented for demonstration. Each result carries
data_mode="simulated" so the agent can say so, and nothing here is presented as
real market data. Daily moves are deterministic per (symbol, date) so a demo
replays the same way, and a caller-specific `scenario` can override moves
(for example "NVDA -6.2%") without affecting anyone else.
"""
import hashlib
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

DATA_MODE = "simulated"

# Base prices are arbitrary demo numbers, not real quotes.
BASE = {
    "AAPL": 212.40, "NVDA": 131.80, "MSFT": 448.10, "GOOGL": 176.30, "AMZN": 198.60,
    "META": 562.20, "TSLA": 248.90, "NFLX": 690.50, "AMD": 158.70, "JPM": 214.30,
    "SPY": 589.20, "QQQ": 512.70,
    "XLK": 236.40, "XLY": 214.80, "XLC": 96.10, "XLF": 47.30,
}
NAMES = {
    "AAPL": "Apple", "NVDA": "Nvidia", "MSFT": "Microsoft", "GOOGL": "Alphabet", "AMZN": "Amazon",
    "META": "Meta", "TSLA": "Tesla", "NFLX": "Netflix", "AMD": "AMD", "JPM": "JPMorgan",
    "SPY": "S and P 500 ETF", "QQQ": "Nasdaq 100 ETF",
    "XLK": "technology sector ETF", "XLY": "consumer discretionary sector ETF",
    "XLC": "communication services sector ETF", "XLF": "financials sector ETF",
}
SECTOR = {
    "AAPL": "XLK", "NVDA": "XLK", "MSFT": "XLK", "AMD": "XLK", "GOOGL": "XLC", "META": "XLC",
    "NFLX": "XLC", "AMZN": "XLY", "TSLA": "XLY", "JPM": "XLF",
}
SECTOR_WORD = {"XLK": "technology", "XLY": "consumer", "XLC": "communication services", "XLF": "bank"}
STOCKS = tuple(s for s in BASE if s in SECTOR)

HEADLINES = {
    "default": [
        "{name} shares move with the broader {sector_name} stocks",
        "Analysts discuss {name}'s next earnings report",
    ],
    "down": ["{name} shares slide as investors react to a cautious outlook"],
    "up": ["{name} shares climb after a stronger-than-expected product update"],
}


@dataclass(frozen=True)
class Quote:
    symbol: str
    name: str
    price: float
    change_pct: float
    as_of: str
    data_mode: str = DATA_MODE


def _daily_move(symbol: str, day: str) -> float:
    """Deterministic pseudo-random move in [-2.5, 2.5] percent."""
    h = int(hashlib.sha256(f"{symbol}:{day}".encode()).hexdigest()[:8], 16)
    return round((h / 0xFFFFFFFF) * 5 - 2.5, 2)


# How the pieces add up: a sector follows its stocks (plus a little of its own), and an index is a
# weighted mix of the sectors, so it always lands between the weakest and the strongest one.
SECTOR_OWN_SHARE = 0.25
INDEX_MIX = {"SPY": {"XLK": 0.4, "XLC": 0.2, "XLY": 0.2, "XLF": 0.2},
             "QQQ": {"XLK": 0.6, "XLC": 0.25, "XLY": 0.15}}


def move(symbol: str, day: str, scenario: dict[str, float] | None = None) -> float:
    """The simulated percent move of a stock, sector or index on a day. A demo event on a stock
    pulls its sector and the indexes along; an event on the symbol itself always wins."""
    if scenario and symbol in scenario:
        return round(scenario[symbol], 2)
    if symbol in INDEX_MIX:
        return round(sum(w * move(etf, day, scenario) for etf, w in INDEX_MIX[symbol].items()), 2)
    if symbol in SECTOR_WORD:
        own = [move(s, day, scenario) for s, etf in SECTOR.items() if etf == symbol]
        return round((1 - SECTOR_OWN_SHARE) * sum(own) / len(own) + SECTOR_OWN_SHARE * _daily_move(symbol, day), 2)
    return _daily_move(symbol, day)


class MockMarket:
    def __init__(self, now=None):
        self._now = now or (lambda: datetime.now(timezone.utc))

    def known(self, symbol: str) -> bool:
        return symbol in BASE

    def quote(self, symbol: str, scenario: dict[str, float] | None = None) -> Quote:
        now = self._now()
        day = now.strftime("%Y-%m-%d")
        pct = move(symbol, day, scenario)
        price = round(BASE[symbol] * (1 + pct / 100), 2)
        return Quote(symbol, NAMES[symbol], price, pct, now.strftime("%Y-%m-%dT%H:%M:%SZ"))

    def market_context(self, symbol: str, scenario: dict[str, float] | None = None) -> dict:
        q = self.quote(symbol, scenario)
        spy, qqq = self.quote("SPY", scenario), self.quote("QQQ", scenario)
        out = {
            "symbol": symbol, "change_pct": q.change_pct,
            "spy_change_pct": spy.change_pct, "qqq_change_pct": qqq.change_pct,
            "relative_to_spy_pct": round(q.change_pct - spy.change_pct, 2),
            "data_mode": DATA_MODE,
        }
        sector = SECTOR.get(symbol)
        if sector:
            s = self.quote(sector, scenario)
            out.update(sector_etf=sector, sector_name=NAMES[sector], sector_change_pct=s.change_pct,
                       relative_to_sector_pct=round(q.change_pct - s.change_pct, 2))
        return out

    def news(self, symbol: str, limit: int = 2, scenario: dict[str, float] | None = None) -> list[dict]:
        if scenario and symbol in scenario:
            # An admin demo event moved this stock. There is no story behind it, so don't
            # hand the model a headline it could present as the cause.
            return [{"title": "No news in the demo feed explains this simulated move",
                     "source": "StockLens demo feed (simulated)"}]
        q = self.quote(symbol, scenario)
        sector_name = SECTOR_WORD.get(SECTOR.get(symbol, ""), "market")
        lead = HEADLINES["down"] if q.change_pct <= -1 else HEADLINES["up"] if q.change_pct >= 1 else []
        items = [t.format(name=q.name, sector_name=sector_name) for t in lead + HEADLINES["default"]]
        return [{"title": t, "source": "StockLens demo feed (simulated)"} for t in items[:limit]]

    def sessions(self, n: int = 5) -> list[str]:
        """Today plus the weekdays before it (weekends have no session), oldest first."""
        d = self._now().date()
        days = [d]
        while len(days) < n:
            d -= timedelta(days=1)
            if d.weekday() < 5:
                days.append(d)
        return [x.isoformat() for x in reversed(days)]

    def usual_moves(self, symbol: str, _scenario=None) -> dict:
        """How much the symbol moved on each of the 60 sessions before today: facts for choosing an
        alert level. Today and demo events are left out, because they are what an alert is for."""
        moves = sorted(abs(move(symbol, d)) for d in self.sessions(61)[:-1])
        return {"symbol": symbol, "name": NAMES[symbol], "sessions": len(moves), "moves": moves}

    def week(self, symbol: str, scenario: dict[str, float] | None = None) -> dict:
        """The last five sessions. Today's close and move are exactly quote(); earlier closes are
        worked back from it with each day's deterministic move, so the numbers add up."""
        days = self.sessions(5)
        q = self.quote(symbol, scenario)
        moves = [move(symbol, d) for d in days[:-1]] + [q.change_pct]
        closes = [q.price]
        for m in reversed(moves[1:]):
            closes.insert(0, round(closes[0] / (1 + m / 100), 2))
        start = closes[0] / (1 + moves[0] / 100)
        out = [{"date": d, "change_pct": m, "close": c} for d, m, c in zip(days, moves, closes)]
        return {"symbol": symbol, "name": NAMES[symbol], "days": out,
                "week_change_pct": round((closes[-1] / start - 1) * 100, 2),
                "best_day": max(out, key=lambda x: x["change_pct"]),
                "worst_day": min(out, key=lambda x: x["change_pct"]),
                "data_mode": DATA_MODE}

    def overview(self, scenario: dict[str, float] | None = None) -> dict:
        """The whole market in one look: SPY, QQQ and the four sector ETFs, strongest first."""
        def q(sym):
            x = self.quote(sym, scenario)
            return {"name": x.name, "price_usd": x.price, "change_pct": x.change_pct}
        sectors = sorted(({"symbol": sym, **q(sym)} for sym in SECTOR_WORD),
                         key=lambda x: -x["change_pct"])
        return {"spy": q("SPY"), "qqq": q("QQQ"), "sectors": sectors,
                "best_sector": {"symbol": sectors[0]["symbol"], "change_pct": sectors[0]["change_pct"]},
                "worst_sector": {"symbol": sectors[-1]["symbol"], "change_pct": sectors[-1]["change_pct"]},
                "data_mode": DATA_MODE}

    def earnings(self, symbol: str, today: date | None = None) -> dict:
        """The next simulated earnings date: deterministic per (symbol, quarter), always a
        weekday, stable within a quarter, and rolls to the next quarter once it has passed."""
        today = today if today is not None else self._now().date()

        def q_date(year: int, quarter: int) -> date:
            qstart = date(year, 3 * (quarter - 1) + 1, 1)
            h = int(hashlib.sha256(f"earn:{symbol}:{year}q{quarter}".encode()).hexdigest()[:8], 16)
            d = qstart + timedelta(days=h % 88)
            while d.weekday() >= 5:
                d += timedelta(days=1)
            return d

        year, quarter = today.year, (today.month - 1) // 3 + 1
        d = q_date(year, quarter)
        if d < today:
            year, quarter = (year + 1, 1) if quarter == 4 else (year, quarter + 1)
            d = q_date(year, quarter)
        return {"symbol": symbol, "name": NAMES[symbol], "date": d.isoformat(),
                "days_until": (d - today).days, "spoken": f"{d.strftime('%B')} {d.day}",
                "data_mode": DATA_MODE}
