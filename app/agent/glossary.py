"""Reviewed one-sentence explanations of common market terms, so a beginner's question gets a
checked answer instead of an improvised one. Neutral on purpose: what a thing is, never
whether to buy it."""
import re

TERMS: dict[tuple[str, ...], str] = {
    ("stock", "share", "equity"): "A stock is a small piece of ownership in a company, and its price changes as people buy and sell it.",
    ("etf", "exchange traded fund"): "An ETF is a fund that holds many stocks or other assets and trades on an exchange like a single stock.",
    ("index", "stock index", "market index"): "An index tracks the combined price of a group of stocks, to show how that part of the market is moving.",
    ("index fund",): "An index fund holds the stocks in an index, so it moves roughly the way that index does.",
    ("s and p 500", "s p 500", "s&p 500", "s and p"): "The S and P 500 is an index of about 500 large companies in the United States, often used to describe the whole market.",
    ("nasdaq", "nasdaq 100"): "The Nasdaq is a stock exchange, and the Nasdaq 100 is an index of 100 of its largest companies outside finance, many in technology.",
    ("dow", "dow jones"): "The Dow Jones is an index of 30 large United States companies, weighted by share price.",
    ("sector",): "A sector is a group of companies in the same kind of business, like technology, banks or energy.",
    ("ticker", "ticker symbol", "symbol"): "A ticker is the short code a stock trades under, like the letters A A P L for Apple.",
    ("market cap", "market capitalization"): "Market cap is the total value of a company's shares: the share price times the number of shares.",
    ("dividend",): "A dividend is money a company pays out to its shareholders, usually from its profits.",
    ("earnings", "earnings report"): "Earnings are a company's profit, which public companies in the United States report every three months.",
    ("eps", "earnings per share"): "Earnings per share is a company's profit divided by its number of shares.",
    ("pe ratio", "p e ratio", "price to earnings ratio", "price to earnings"): "The price to earnings ratio compares a company's share price with its yearly profit per share.",
    ("revenue",): "Revenue is all the money a company brings in from sales, before any costs are taken out.",
    ("guidance",): "Guidance is a company's own estimate of its future sales or profit.",
    ("bull market",): "A bull market is a long stretch of rising prices, often counted as a gain of 20 percent or more from a low.",
    ("bear market",): "A bear market is a drop of 20 percent or more from a recent high.",
    ("correction", "market correction"): "A correction is a drop of 10 percent or more from a recent high.",
    ("volatility",): "Volatility is how much and how quickly a price moves up and down.",
    ("volume", "trading volume"): "Volume is the number of shares traded in a period, such as one day.",
    ("diversification",): "Diversification means spreading money across different investments, so one of them falling matters less.",
    ("portfolio",): "A portfolio is all the investments a person or fund holds.",
    ("ipo", "initial public offering"): "An IPO is the first time a company sells its shares to the public.",
    ("stock split", "split"): "A stock split divides each share into more shares at a lower price, without changing the total value.",
    ("short selling", "shorting"): "Short selling is borrowing shares to sell now and buying them back later, which gains if the price falls and loses if it rises.",
    ("market order",): "A market order is an instruction to buy or sell right away at the best price available.",
    ("limit order",): "A limit order is an instruction to buy or sell only at a chosen price or better.",
    ("bond",): "A bond is a loan to a company or government that pays interest and is repaid on a set date.",
    ("blue chip", "blue chip stock"): "A blue chip is a large, long established company that is widely known.",
}


def _norm(term: str) -> str:
    t = re.sub(r"[^a-z0-9& ]", "", term.lower().replace("-", " ").replace("/", " "))
    return re.sub(r"\s+", " ", re.sub(r"^(a|an|the) ", "", t.strip())).strip()


_LOOKUP = {_norm(name): text for names, text in TERMS.items() for name in names}
_ASK = re.compile(r"^(?:(?:so|and|um|okay|ok|hey) )*(?:what is|whats|what are|what does|explain|define|can you explain)"
                  r" (?:an? |the )?(?P<term>.+?)(?: means?| stand for)?(?: please)?$")


def lookup(term: str) -> str | None:
    t = _norm(term)
    return _LOOKUP.get(t) or (_LOOKUP.get(t[:-1]) if t.endswith("s") else None)


def asked_term(text: str) -> str | None:
    """The term, when the whole question is "What is X?" / "What does X mean?" and X is in the
    glossary. "What's my portfolio worth?" and "What is Nvidia's price?" are not."""
    m = _ASK.match(re.sub(r"\s+", " ", re.sub(r"[^a-z0-9& ]", "", text.lower().replace("-", " ").replace("/", " "))).strip())
    return _norm(m["term"]) if m and lookup(m["term"]) else None
