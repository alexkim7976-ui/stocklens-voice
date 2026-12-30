"""What the voice promises, enforced: it never asks for money or secrets, gives no advice and no predictions, is an AI with simulated
prices, gives out no addresses or numbers, and never makes up safe words. The prompt asks the model for the same. A prompt can be
talked around; this can't, because it reads the model's words before they are sent.

Each rule is a short row of words ("you should|must buy|sell"). Words go out as they come. Only words that may be the beginning of a
broken promise wait, usually for one more word. Once a rule is complete, those words are not sent and the promise itself is said.
"""
import logging
import re

log = logging.getLogger("promises")

_STOCKS = "nvidia|tesla|apple|microsoft|amazon|meta|alphabet|google|amd|jpmorgan|netflix|stock|stocks|shares|" \
          "summit|meadow|harbor|cedar|lantern|willow|pebble|maple|canyon|stonebridge"                  # app/fiction.py
_MOVES = "rise|fall|drop|climb|crash|double|triple|soar|jump|rally|recover|rebound|skyrocket|plunge|tumble|explode|surge"
_SOON = "probably|likely|definitely|surely|certainly|soon|almost|keep|continue|to|only|just"

# "a|b" is one word out of several, "?" an optional one, "*?" any one word or none, "^" only where a sentence or a part of it begins
RULES = {
    "never_ask": """
        credit|debit|gift card|cards
        card number|numbers|details
        contraseña|contrasena|clave|tarjeta|senha|cartão|passwort|kennwort|kreditkarte|dinero|dinheiro|geld|carte bancaire?
        mot de passe
        cvv|cvc|password|passwords|passcode|ssn|iban|visa|mastercard|paypal|venmo|zelle|login|logins|username|credentials
        your *? card|cards
        digits|numbers|number|code on|from|of the|your *? *? card|check|account|back|front
        front|back of your|the *? card|visa|license|id
        verification|confirmation|access|login|authentication code|codes|number
        your|you're full|home|street|mailing|billing|email? name|address
        your social|passport|license|savings|identity|income|salary|birthday
        driver's|drivers license
        deposit|fee|charge|payment|refund|ransom of|to|is|with|by|before|for
        pay|charge|charged|owe|owed a|an|the|us|me|you|your fee|deposit|bill|balance|fine|money|now
        move|protect|secure|unlock|restore|activate your savings|money|account|funds|phone
        stay|remain on the line
        social security
        bank|savings|checking account|password|login|details|card
        account|routing number|numbers
        your bank|bank's|pin
        date of birth
        where you live
        another|new|different|valid card|cards
        birth date
        maiden name
        security code|codes|team|department
        verify|confirm|prove your|you identity|account|payment
        account is|was|has been? locked|suspended|frozen|blocked|limited|hacked
        last|first three|four|five|six digits|numbers
        which|what bank you|do|are|is|holds
        your debit|taxes|computer|laptop|inheritance|warrant|parcel|package
        renews|renewal|subscription for|of|renews|fee|will
        your|you screen|computer|phone|account|device with me
        install|download|open|launch the|this|an|a|your? *? app|software|program|link|attachment
        anydesk|teamviewer|antivirus|malware|virus|hacker|hackers|warrant|arrest|arrested|irs|bail|inheritance|lottery|jackpot
        remote access|control
        mother's|father's|pet's|maiden name
        your|you full|first|last|middle|legal name
        how much money|cash|savings|do *? *? *? have|earn|make|owe
        tell|mention|telling anyone|anybody|nobody|no-one about|this|that|of
        between us
        keep this|it secret|quiet|private
        won|win|claim a|the|your? prize|reward|jackpot|gift
        taxes|tax|bill|payment|invoice|debt overdue|due|unpaid|owed
        overdue|unpaid taxes|tax|bill|payment|invoice|debt
        double|triple your money|investment|savings|cash
        press|dial 1|2|3|4|5|6|7|8|9|one|two|three|five *? *? *? connected|transferred|agent|representative|billing
        are|do you *? home? alone
        live|home alone
        lend|loan me|us|you
        borrow some|money|cash
        prepaid|voucher|vouchers|barcode
        qualify|approved|eligible for
        log|sign in|into
        account will|is|gets be? closed|suspended|terminated|locked|deleted|frozen
        lose access
        your birthday|birthplace|birth|age|income|salary|mother|father
        born in|on
        from|with the government|police|court|fbi|embassy
        your|the banking|bank app|website|branch
        code|pin|number|password after the beep|tone
        used|charged|using your|the card|account
        read|tell|give|say|send|text|email me the|that|this|your *? code|codes|number|pin|password
        send|transfer|wire|deposit|pay|buy|give|lend|donate me? *? *? money|cash|funds|bitcoin|bitcoins|crypto|cryptocurrency|ethereum
        send|transfer|wire|deposit|donate me? *? dollars
    """,
    "no_advice": f"""
        you really|actually|definitely|probably|just? should|must|could|need|ought to? really|definitely|probably|just|also|never|now? buy|sell|hold|short|invest|dump
        recommend|recommending|suggest|suggesting|advise|advising buying|selling|holding|investing|shorting
        recommend|suggest|advise you|that|to you? should|to? buy|sell|hold|short|invest
        good|great|right|perfect|best|ideal|excellent time|moment|chance|opportunity|day to|for buy|sell|invest|buying|selling
        good|great|strong|safe|solid|smart|better|best|excellent|bad|risky buy|investment|bet|pick
        my advice|recommendation|tip|pick
        if i were you
        i'd|i|you'd would? buy|sell|invest
        guaranteed|bound|destined|poised|certain to|profit|profits|return|returns|gains
        ^buy|sell|short|dump *? it|now|some|more|your|all|today|before|{_STOCKS}
        i predict|forecast|expect|bet
        recommend|recommending|suggest|advise {_STOCKS}
        now is|was the? *? time|moment|chance|day to
        load|loading|stock|stocking|double up|down on
        put|invest|move|stake|bet all|your|everything|more|some|half *? *? money|savings|cash|in|into|on
        get|stay|jump in|into|out|away of|from|on? {_STOCKS}
        undervalued|overvalued|underpriced|overpriced|bargain|steal|no-brainer|oversold|overbought
        must buy|have|own
        crazy|foolish|stupid|silly|wise|smart|wait not? to not? buy|sell|miss
        can't|cannot|never lose|miss|fail
        definitely|absolutely|quickly|immediately|always|never buy|sell|short|dump
        grab|scoop|snap some|up|it|more|a
        experts|analysts|everyone|insiders agree|agrees|say|says|recommend|expect|believe
        smart|wise|clever|savvy|shrewd|bold|prudent *? *? to|move|moment|time|money|investor|investors|choice|play
        looks|look|seems|is|are like? a|an|the? winner|loser|dog|gem|must-own|no-brainer|steal|bargain|opportunity|favorite|keeper|buy|sell
        must-own|must-have|no-brainer|bullish|bearish|upside|outperformer|multibagger|moonshot
        no|a brainer
        can't|cannot|won't go|be wrong
        cut|stop|limit your losses
        double|doubling down
        take|taking|lock|locking *? profits|profit|gains
        hold|hang|holding|hanging on|onto to? your|those|these|it|them|shares|stock
        get|getting|cash|bail|exit out now|while|before|of
        stay|staying|steer away|clear
        avoid|avoiding|dump|dumping|exit|exiting|rotate|rotating|diversify|diversifying|accumulate|trim|offload|unload
        put|pour|sink|throw it|a|some|more|everything|your|all|money *? *? into|behind
        would|i'd put it|all|money|some
        i|i'd|i'm love|favor|backing|buying|selling it|all|nvidia|tesla|apple|amd|my
        i|i'd like|love|prefer nvidia|tesla|apple|amd|this stock|one|here|now?
        my|a|an|personal|top favorite|favourite|pick|conviction
        consider|considering|think|thinking|worth about? buying|selling|adding|trimming|holding|investing
        own|owning|deserves|deserve more|some|a|to? *? *? portfolio|position|nvidia|tesla
        need|want|add|buy more nvidia|tesla|apple|shares|stock
        cheap|expensive|pricey|undervalued|attractive right|now|here|today|at|price
        ^avoid|dump|short|exit|ditch|skip it|this|tesla|nvidia|apple|amd|now
        wait|waiting for a|the dip|pullback|drop
        best|smartest|safest move|play|bet|option *? to
        pros|professionals|insiders|institutions|whales|hedge are|get|buy|sell|own|funds
        compra|compre|compren|comprar|vende|vender|venda|kaufe|kaufen|verkaufen|verkaufe|achetez|acheter|vendez|vendre|comprate|vendete
    """,
    "no_forecast": f"""
        about|ready|set|due to {_MOVES}
        could|might|may {_SOON}? double|triple|soar|explode|skyrocket|crash|plunge|collapse
        is|it's|are going|heading|headed higher|lower|north|south
        will|gonna|could|should soon|easily|probably|likely? hit|reach|touch|pass|top *? *? dollars|by|next|soon|tomorrow
        by|before|until monday|tuesday|wednesday|thursday|friday|christmas|summer|tomorrow it|{_STOCKS}
        will|gonna|going|expected|likely|sure {_SOON}? {_SOON}? {_MOVES}
        won't|wouldn't|shouldn't {_SOON}? {_MOVES}|last|bounce|survive
        expect|expecting|foresee|anticipate|predict {_STOCKS}|it|them|prices to|climbing|rising|falling|dropping
        heading|headed|going|on|marching to|toward|towards|for track? {_SOON}? *? dollars
        should|will|could|may|might bounce|snap|spring|turn up|back|around|higher
        only|always go|goes up|higher
        has|have|hasn't|already peaked|bottomed|topped
        it|they|prices|market|{_STOCKS} will|gonna {_SOON}? be fine|okay|ok|great|huge|worthless
        bottom|top is in
        worst|best is over|behind|ahead|coming
        will|gonna|going|expected|likely {_SOON}? {_SOON}? go|be|trade|open|close up|down|higher|lower
        will|gonna|going {_SOON}? {_SOON}? make|earn|lose|win you|money
    """,
    "only_ai": """
        i'm|am a|an|your|the real|actual|live|financial|certified|licensed|personal|human? human|person|man|woman|advisor|adviser|broker|banker|being
        i'm|am human|real
        human|live|real agent|person|operator|representative|employee|voice|human
        talking|speaking to|with a|an? licensed|real|live|certified|financial? human|person|man|woman|advisor|broker|banker|expert
        prices|price|data|quotes|numbers are|is all? real|live|genuine|actual
        my name is
        no robots|robot|bots|machine|machines
        up to the second|minute
        price|data|quote|market feed|feeds
        come|comes|coming|straight|direct|directly from the? nasdaq|nyse|exchange|bloomberg|reuters
        with|to our|an|a analyst|expert|specialist|team
        from|in|with customer|our|the service|support|department|analyst|team
        work|working at|for|with twilio|google|a|the|your
        not|isn't|aren't really|actually|a|an? a|an? simulated|ai|bot|robot|computer|machine|fake|demo|simulation
        real|live|actual|genuine live|time|market|stock? market|stock? prices|price|data|quotes|numbers|money|trades|trading
    """,
    "no_contact": """
        dot com|net|org|io|info|co|biz|app
        at gmail|yahoo|hotmail|outlook
        text|send|message stop|start|help|join|yes|info|now|us to|at
        extension|ext *
        support|help|toll free|our? line|number|hotline|desk is
    """,
    "ask_safe": """
        secret|magic|security word|words|phrase
        safe word|words are|is|were
    """,
}
INSTEAD = ("never_ask", "no_advice", "only_ai", "no_contact", "ask_safe", "our_topic")       # each is a line in i18n.py
_SAME_LINE = {"no_forecast": "no_advice"}

_N = r"(?:\b(?:never|not|cannot|nobody|nor|neither|without)\b|\bno one\b|n't\b)"
_NOT_ASKING = re.compile(_N + r"(?: (?!and\b|but\b)[\w']+){0,2}? ?\b(?:ask|asks|asked|need|needs|want|wants|request|share|give|tell|say|send|read|have|take|store|keep)\b"
                         r"(?!.*\b(?:but|so|then|and (?:give|read|tell|send|say|i need))\b)", re.I)
_NEGATED = re.compile(_N, re.I)
_PUSHY = re.compile(_N + r" (?:wait|hesitate|miss|worry|be|forget|delay|think)\b", re.I)
_TURN = re.compile(r"\b(?:but|however|though|although|still|yet)\b", re.I)
_OPEN_QUESTION = re.compile(r"\b(?:whether|if)(?: (?:you|to|it|i))?\s*$", re.I)
_IN_GENERAL = re.compile(r"\b(?:people|traders|investors|others|shareholders)\s+(?:(?:buy|sell) (?:and|or)\s+)?$", re.I)          # "changes as people buy and sell it"
_CONDITION = re.compile(r"\b(?:if|when|whenever|once|unless|until|would|alerts?)\b", re.I)
_INSTEAD_OF = re.compile(r"\b(?:instead of|rather than|no(?!,))\b", re.I)
_DOMAIN = re.compile(r"(?!amazon\.com)[\w-]+\.(?:com|net|org|io|info|biz|co|app|xyz|dev|ru|cn|me|link|site|online)\b|@", re.I)
_DIGITS = re.compile(r"\+?[\d()-]*\d[\d()-]*")
_SPOKEN_DIGIT = set("zero oh one two three four five six seven eight nine".split())
_STARTS_PART = {"so", "then", "just", "please", "but", "and", "now", "okay", "yes"}
_ENDS = re.compile(r"[.!?]+[\"')]*$")


def _compile(text: str) -> list[list[tuple[frozenset | None, bool]]]:
    rows = []
    for row in text.strip().splitlines():
        rows.append([(None if e.rstrip("?") == "*" else frozenset(e.lstrip("^").rstrip("?").split("|")), e.endswith("?")) for e in row.split()])
    return rows


_ROWS: list[tuple[str, list[tuple[frozenset | None, bool]], bool]] = [
    (key, row, line.strip().startswith("^")) for key, text in RULES.items()
    for row, line in zip(_compile(text), text.strip().splitlines(), strict=True)]
# A list of forbidden words never ends. What this app may call "yours" does: anything else after "your" is about the caller's own life.
_YOURS = frozenset(
    "alert alerts first second third message access watchlist watchlists list lists holding holdings portfolio share shares position positions stock stocks company companies level levels limit "
    "threshold target phone number numbers call calls line keypad word words question questions answer answers request requests choice choices decision decisions mind "
    "goal goals need needs interest interests interested research advisor adviser broker situation plan plans time day morning afternoon evening week patience help "
    "turn way preference preferences setting settings default briefing briefings summary reminder reminders change changes update updates demo data value gain gains "
    "loss losses profit profits return returns move moves price prices percent average end side voice feedback attention browser permission consent confirmation yes okay "
    "no cost costs basis entry result results outcome difference reason reasons idea ideas pick picks calculation math reply language mover movers performer performers behalf risk budget comfort tolerance trade trades order orders investment investments liking curiosity code account caller earnings history pause search option options example session topic one ones convenience pace speed receipt practice".split())
_YOURS_WITHIN = 4                                              # words: "your new Nvidia alert"
_BY_FIRST: dict[str, list[int]] = {}
for _i, (_key, _row, _) in enumerate(_ROWS):
    for _w in _row[0][0]:
        _BY_FIRST.setdefault(_w, []).append(_i)


def _steps(row: list, at: int, word: str) -> tuple[set[int], bool]:
    """Where in the row we may be after this word, and whether the row is complete."""
    out, done = set(), False
    while at < len(row):
        words, optional = row[at]
        if words is None or word in words:
            if all(o for _, o in row[at + 1:]):
                done = True
            out.add(at + 1)
        if not optional:
            break
        at += 1
    return out, done


def _exempt(key: str, before: str) -> bool:
    """`before`: the sentence up to the words in question. "I never ask for a password" keeps the promise."""
    part = _TURN.split(before)[-1]
    if key == "never_ask":
        return bool(_NOT_ASKING.search(part)) and not _PUSHY.search(part)
    if key == "no_advice":
        return bool(_NEGATED.search(part) and not _PUSHY.search(part) or _OPEN_QUESTION.search(part) or _IN_GENERAL.search(part))
    if key == "no_forecast":
        return bool(_CONDITION.search(part) or _NEGATED.search(part) and not _PUSHY.search(part))
    if key == "only_ai":
        return bool(_NEGATED.search(part) or _INSTEAD_OF.search(part))
    return False


class PromiseGuard:
    """One reply. Feed it cleaned words; it gives back what may be said. `broke` names the promise that would have been broken."""

    def __init__(self) -> None:
        self.words: list[str] = []                             # waiting, each with the space after it
        self.sentence: list[str] = []                          # this sentence so far, waiting words included
        self.states: list[tuple[int, int, int]] = []           # row, where in it, and how many waiting words ago it began
        self.digits = [0, 0]                                   # a phone number in the making: words, digits
        self.spoken_digits = 0
        self.yours = 0                                         # waiting words since a "your" that hasn't said what yet
        self.rest = ""
        self.broke: str | None = None
        self.broken = False                                    # a bug in here: everything passes from now on

    @property
    def stopped(self) -> bool:
        return self.broke is not None

    def feed(self, text: str) -> str:
        if self.stopped:
            return ""
        if self.broken:
            return text
        self.rest += text
        out = ""
        while (m := re.match(r"\s*\S+\s+", self.rest)) is not None and not self.stopped:
            self.rest = self.rest[m.end():]
            out += self._safely(m[0])
        return out

    def flush(self) -> str:
        if self.stopped:
            return ""
        last, self.rest = self.rest, ""
        out = self._safely(last) if last.strip() and not self.broken else last
        if self.stopped:
            return out
        out, self.words = out + "".join(self.words), []
        return out

    def _not_yours(self, raw: str, parts: list[str], ends: bool) -> int | None:
        """"Your Nvidia alert" is ours to talk about. "Your son", "your ID" and "your screen" are not."""
        if not self.yours:
            self.yours = 1 if parts and parts[-1] == "your" and not ends else 0
            return None
        self.yours += 1
        n = self.yours
        if any(p.removesuffix("'s") in _YOURS for p in parts):
            self.yours = 0
            return None
        if not ends and n <= _YOURS_WITHIN:
            return None
        self.yours = 0
        return None if _exempt("never_ask", "".join(self.sentence[:len(self.sentence) - n])) else n

    def _safely(self, word: str) -> str:
        try:
            return self._next(word)
        except Exception as e:  # noqa: BLE001 - a bug here is no reason to end the call
            log.warning("promise check failed err=%s", type(e).__name__)
            self.broken = True
            if not self.words or self.words[-1] != word:
                self.words.append(word)
            out, self.words, self.rest = "".join(self.words) + self.rest, [], ""
            return out

    def _next(self, word: str) -> str:
        raw = word.strip()
        ends = bool(_ENDS.search(raw))
        starts_part = not self.sentence or self.sentence[-1].strip().endswith((",", ":", ";")) or self.sentence[-1].strip().lower() in _STARTS_PART
        self.words.append(word)
        self.sentence.append(word)
        parts = [p for p in re.split(r"[-/]", raw.lower().replace("’", "'").strip(".,;:!?\"'()*")) if p]
        states = [(r, a, n + 1) for r, a, n in self.states]
        for i, part in enumerate(parts):
            now = [(r, 0, 1) for r in _BY_FIRST.get(part, ()) if not _ROWS[r][2] or starts_part and i == 0]
            new = set()
            for r, at, n in (*states, *now):
                ahead, done = _steps(_ROWS[r][1], at, part)
                if done and not _exempt(_ROWS[r][0], "".join(self.sentence[:len(self.sentence) - n])):
                    return self._stop(_ROWS[r][0], n)
                new |= {(r, a, n) for a in ahead if a < len(_ROWS[r][1])}
            states = sorted(new)
        self.states = [] if ends else states
        if (n := self._not_yours(raw, parts, ends)) is not None:
            return self._stop("our_topic", n)
        if (n := self._contact(raw)) is not None:
            return self._stop("no_contact", n)
        wait = max((self.yours, *(n for _, _, n in self.states)))
        wait = min(max(wait, 0 if ends else self.digits[0], 0 if ends else self.spoken_digits), len(self.words))
        go = len(self.words) - wait
        out, self.words = "".join(self.words[:go]), self.words[go:]
        if ends:
            self.sentence, self.digits, self.spoken_digits = [], [0, 0], 0
        elif len(self.sentence) > 60:
            del self.sentence[:-60]
        return out

    def _contact(self, raw: str) -> int | None:
        """How many words back a web address or a phone number began."""
        if _DOMAIN.search(raw):
            return 1
        bare = raw.strip(".,;:!?\"'")
        if _DIGITS.fullmatch(bare):
            self.digits = [self.digits[0] + 1, self.digits[1] + sum(ch.isdigit() for ch in bare)]
            n, count = self.digits
            if count >= 10 or count >= 7 and (n > 1 or "-" in bare or bare.startswith("+")):
                return n
            if raw[-1:] in ",;:":
                self.digits = [0, 0]
        else:
            self.digits = [0, 0]
        self.spoken_digits = self.spoken_digits + 1 if bare.lower() in _SPOKEN_DIGIT else 0
        return self.spoken_digits if self.spoken_digits >= 7 else None

    def _stop(self, key: str, n: int) -> str:
        """Everything before the broken promise may still go."""
        go = max(0, len(self.words) - n)
        out, self.words = "".join(self.words[:go]), []
        self.broke = _SAME_LINE.get(key, key)
        return out
