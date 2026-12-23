"""J2: the simulated market must add up. Stocks move, sectors follow their stocks, and the indexes
follow the sectors, so an index can never beat its strongest sector. Written before the code."""
from datetime import datetime, timedelta, timezone

from app.market.mock import SECTOR, SECTOR_WORD, STOCKS, MockMarket, _daily_move

START = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)
DAYS = [START + timedelta(days=d) for d in range(120)]


def test_an_index_is_always_between_its_weakest_and_strongest_sector():
    for day in DAYS:
        m = MockMarket(now=lambda: day)
        o = m.overview()
        lo, hi = o["worst_sector"]["change_pct"], o["best_sector"]["change_pct"]
        assert lo <= o["spy"]["change_pct"] <= hi and lo <= o["qqq"]["change_pct"] <= hi, day


def test_a_sector_goes_the_way_its_stocks_go():
    agree = total = 0
    for day in DAYS:
        m = MockMarket(now=lambda: day)
        for etf in SECTOR_WORD:
            avg = [m.quote(s).change_pct for s in STOCKS if SECTOR[s] == etf]
            avg = sum(avg) / len(avg)
            if abs(avg) > 0.8:
                total += 1
                agree += (m.quote(etf).change_pct > 0) == (avg > 0)
    assert total > 100 and agree / total > 0.98


def test_stock_moves_are_what_they_were():
    m = MockMarket(now=lambda: START)
    assert all(m.quote(s).change_pct == _daily_move(s, "2026-12-01") for s in STOCKS)


def test_a_demo_crash_pulls_its_sector_and_the_market_along():
    m = MockMarket(now=lambda: START)
    before, after = m.overview(), m.overview({"NVDA": -20})
    tech = lambda o: next(s["change_pct"] for s in o["sectors"] if s["symbol"] == "XLK")  # noqa: E731
    assert tech(after) < tech(before) and after["spy"]["change_pct"] < before["spy"]["change_pct"]
    assert m.quote("SPY", {"NVDA": -20, "SPY": 1}).change_pct == 1       # an explicit event still wins


def test_the_week_of_an_index_uses_the_same_rule():
    m = MockMarket(now=lambda: DAYS[10])
    for d in m.week("SPY")["days"]:
        day = MockMarket(now=lambda: datetime.fromisoformat(d["date"] + "T15:00:00+00:00"))
        assert d["change_pct"] == day.quote("SPY").change_pct
