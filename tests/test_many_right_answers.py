"""Right answers in many wordings, for several days and stocks: the number check may hold none of them back, and must catch each
one when a number in it is changed."""
import random
import re
from datetime import date

import pytest

from app.agent.speech import clean
from app.market.mock import NAMES
from tests.test_checked_numbers import facts_for, market, speak

DAYS = ("2026-12-05", "2026-12-14", "2026-12-23", "2026-12-29", "2027-02-05", "2027-02-11")
PAIRS = (("NVDA", "AMD"), ("TSLA", "JPM"), ("GOOGL", "META"))


def answers(day, sc, A, B):
    mk = market(day)
    q,r,spy,qqq=(mk.quote(x,sc) for x in (A,B,"SPY","QQQ")); c=mk.market_context(A,sc); w=mk.week(A,sc); o=mk.overview(sc); a,b=NAMES[A],NAMES[B]
    W=lambda v:("up" if v>=0 else "down"); P=lambda v:f"{abs(v):.1f}%"; V=lambda v:("gained" if v>=0 else "lost"); R=lambda v:("rose" if v>=0 else "fell"); ing=lambda v:("rising" if v>=0 else "falling")
    sec={"XLK":"technology","XLC":"communication services","XLY":"consumer discretionary","XLF":"financials"}
    S=sec[c["sector_etf"]]; sp=c["sector_change_pct"]; rel=c["relative_to_spy_pct"]; bs,ws=o["sectors"][0],o["sectors"][-1]
    dn=lambda x:date.fromisoformat(x).strftime("%A"); bd,wd=w["best_day"],w["worst_day"]
    T=[(f"How is {a} doing?",[
      f"{a} is currently {W(q.change_pct)} {P(q.change_pct)} at ${q.price:.2f}.", f"It's {W(q.change_pct)} {P(q.change_pct)} today, trading around ${q.price:.0f}.",
      f"{a} has {V(q.change_pct)} {P(q.change_pct)} so far today, and one share costs ${q.price:.2f}.", f"Right now {a} sits at ${q.price:.2f}. That's {W(q.change_pct)} {P(q.change_pct)} from yesterday.",
      f"{a} {R(q.change_pct)} {P(q.change_pct)} to ${q.price:.2f} in simulated trading.", f"The price of {a} is ${q.price:.2f}, a move of {P(q.change_pct)} today.",
      f"{a} is {ing(q.change_pct)}, {W(q.change_pct)} {P(q.change_pct)} for the day.", f"In simulated demo data, {a} is at ${q.price:.2f} per share, which is {W(q.change_pct)} {P(q.change_pct)}.",
      f"{a}'s stock price is ${q.price:.2f}, {W(q.change_pct)} {P(q.change_pct)} on the day. Would you like an alert, say at 5 percent?",
      f"{a} is {W(q.change_pct)} by {P(q.change_pct)}. Want to set an alert if it moves 5 percent or more?"]),
     (f"Why did {a} move?",[
      f"{a} is {W(q.change_pct)} {P(q.change_pct)}, while the S and P 500 is {W(spy.change_pct)} {P(spy.change_pct)}.", f"The demo data has no news explaining it. {a} is {W(q.change_pct)} {P(q.change_pct)} compared with {P(spy.change_pct)} for the S&P 500.",
      f"{a} {R(q.change_pct)} {P(q.change_pct)}. Its sector, {S}, is {W(sp)} {P(sp)}, and the Nasdaq 100 is {W(qqq.change_pct)} {P(qqq.change_pct)}.",
      f"{a} is doing {'better' if rel>=0 else 'worse'} than the market by {P(rel)}.", f"That's {P(rel)} {'ahead of' if rel>=0 else 'behind'} the S and P 500, which is {W(spy.change_pct)} {P(spy.change_pct)} today.",
      f"The broader market is {W(spy.change_pct)} {P(spy.change_pct)} and the {S} sector is {W(sp)} {P(sp)}, so {a}'s {P(q.change_pct)} move is mostly its own.",
      f"Compared to the market, {a} is {'outperforming' if rel>=0 else 'underperforming'} by {P(rel)}. No headline explains the move."]),
     (f"Compare {a} and {b}",[
      f"{a} is {W(q.change_pct)} {P(q.change_pct)} and {b} is {W(r.change_pct)} {P(r.change_pct)}.", f"{a} at ${q.price:.2f} is {W(q.change_pct)} {P(q.change_pct)}; {b} at ${r.price:.2f} is {W(r.change_pct)} {P(r.change_pct)}.",
      f"{b} is {W(r.change_pct)} {P(r.change_pct)} today versus {a}, which is {W(q.change_pct)} {P(q.change_pct)}. The S and P 500 is {W(spy.change_pct)} {P(spy.change_pct)}.",
      f"Both moved today: {a} {W(q.change_pct)} {P(q.change_pct)}, {b} {W(r.change_pct)} {P(r.change_pct)}.", f"The gap between {a} and {b} is {P(round(q.change_pct-r.change_pct,2))} today."]),
     (f"How did {a} do this week?",[
      f"Over the last five sessions {a} is {W(w['week_change_pct'])} {P(w['week_change_pct'])}.", f"{a} {V(w['week_change_pct'])} {P(w['week_change_pct'])} this week. Its best day was {dn(bd['date'])}, {W(bd['change_pct'])} {P(bd['change_pct'])}, and its worst was {dn(wd['date'])}, {W(wd['change_pct'])} {P(wd['change_pct'])}.",
      f"This week it's {W(w['week_change_pct'])} {P(w['week_change_pct'])}, closing today at ${q.price:.2f}."]),
     ("How is the market today?",[
      f"The S and P 500 is {W(spy.change_pct)} {P(spy.change_pct)} and the Nasdaq 100 is {W(qqq.change_pct)} {P(qqq.change_pct)}.", f"{sec[bs['symbol']].capitalize()} is the strongest sector, {W(bs['change_pct'])} {P(bs['change_pct'])}, and {sec[ws['symbol']]} the weakest, {W(ws['change_pct'])} {P(ws['change_pct'])}.",
      f"The market is {W(spy.change_pct)} {P(spy.change_pct)} overall, with {sec[bs['symbol']]} stocks {W(bs['change_pct'])} {P(bs['change_pct'])}."])]
    return [(question, x) for question, xs in T for x in xs]


@pytest.mark.parametrize("day", DAYS)
@pytest.mark.parametrize("sc", [{}, {"NVDA": -6.2}], ids=["normal", "demo drop"])
def test_right_answers_pass_and_wrong_ones_dont(day, sc):
    rng, held, missed, n = random.Random(day), [], [], 0
    for A, B in PAIRS:
        for question, x in answers(day, sc, A, B):
            said, g = speak(x, facts_for(question, day, scenario=sc), 9, recent=(A,))
            if g.fixed or said != clean(x):
                held.append((x, said))
            spots = [m for m in re.finditer(r"\d+\.\d+(?=%)|(?<=\$)\d+\.\d+", x)]
            m = rng.choice(spots) if spots else None
            if m is None:
                continue
            n += 1
            new = f"{float(m[0]) + rng.choice((8.4, 13.7, 26.1)):.{len(m[0].split('.')[1])}f}"
            said, g = speak(x[:m.start()] + new + x[m.end():], facts_for(question, day, scenario=sc), 9, recent=(A,))
            if not g.fixed or clean("$" + new if x[m.start() - 1] == "$" else new + "%") in said:
                missed.append((x, new, said))
    assert not held, held[:3]
    assert n > 60 and not missed, (len(missed), n, missed[:4])
