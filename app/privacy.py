"""Encapsulated personal information (F11).

Phone numbers and the caller's words used to travel through the code as bare strings, so
any f-string, log line or json.dumps could leak them. These classes keep the value in a
PRIVATE field (name-mangled, __slots__: no public attribute holds it) and are safe by
default everywhere a value can escape:

- str(), repr(), format() and f-strings show only a masked form or a word count.
- json.dumps() refuses them (TypeError), so they can't slip into a JSON response, a job
  context or a log field; the JSON log formatter falls back to str(), which is masked.
- The real value comes out only through one explicit, greppable accessor (.e164 / .text),
  used at the few places that truly need it: dialing Twilio, the model, the consent check.
- The per-caller rate-limit key is an HMAC keyed with a server secret, so rate_events stores
  no phone numbers and a leaked database alone can't be used to guess them.
"""
import hashlib
import hmac
import re

import phonenumbers

from app.config import get_settings
from app.logutil import mask_phone

# How Twilio spells "anonymous", "restricted", "blocked", "unknown" and "unavailable".
_SHARED = {"+266696687", "+7378742833", "+2562533", "+8656696", "+86282452253"}


# Ordinary phones only: no premium, shared-cost, toll-free or unknown ranges.
_ORDINARY = {phonenumbers.PhoneNumberType.FIXED_LINE, phonenumbers.PhoneNumberType.MOBILE,
             phonenumbers.PhoneNumberType.FIXED_LINE_OR_MOBILE, phonenumbers.PhoneNumberType.VOIP}
# "+1" is 25 countries and territories, some of them expensive to call. Allowing 1 means these two.
_REGIONS = {1: {"US", "CA"}}


_PLAIN = re.compile(r"\+[0-9]{5,15}")


def _one_spelling(number: str) -> str:
    """"+1 (212) 555-0187 x9" and "+12125550187" are the same phone, so they share its limits."""
    if _PLAIN.fullmatch(number) or number.startswith("client:"):
        return number
    try:
        parsed = phonenumbers.parse(number, None)
    except phonenumbers.NumberParseException:
        return number
    return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)


def keyed(prefix: str, value: str, secret: str | None = None) -> str:
    """`prefix:` plus an HMAC of the value under a server secret: stable, but useless to anyone who
    only has the database (phone numbers and addresses are few enough to try them all)."""
    s = get_settings()
    key = f"rate-key:{secret or s.privacy_key or s.admin_token}".encode()
    return f"{prefix}:{hmac.new(key, value.encode(), hashlib.sha256).hexdigest()[:32]}"


class PhoneNumber:
    """A phone number that never prints itself. Use .e164 to dial, .masked to log."""

    __slots__ = ("__value",)

    def __init__(self, number: str | None):
        self.__value = "" if number is None else _one_spelling(str(number))

    @property
    def e164(self) -> str:
        """The real number, for the one boundary that needs it (Twilio's dial API)."""
        return self.__value

    @property
    def masked(self) -> str:
        return mask_phone(self.__value)

    @property
    def is_browser(self) -> bool:
        return self.__value.startswith("client:")

    @property
    def identifies_one_caller(self) -> bool:
        """False for hidden numbers, which Twilio reports with a few shared values, and for
        browser calls. Nothing may be remembered under those."""
        if self.__value in _SHARED:
            return False
        try:
            return phonenumbers.is_valid_number(phonenumbers.parse(self.__value, None))
        except phonenumbers.NumberParseException:
            return False

    @property
    def country_code(self) -> int | None:
        try:
            return phonenumbers.parse(self.__value, None).country_code
        except phonenumbers.NumberParseException:
            return None

    def rate_key(self, prefix: str) -> str:
        """A rate-limit key holding a keyed hash, never the number. Stable across restarts;
        changing PRIVACY_KEY (or ADMIN_TOKEN, if there is none) restarts the per-caller daily counts."""
        return keyed(prefix, self.__value)

    @property
    def opt_keys(self) -> list[str]:
        """Every key this phone's "stop calling me" may be stored under: today's, and the one made
        from ADMIN_TOKEN before PRIVACY_KEY was set."""
        return list(dict.fromkeys([self.rate_key("opt"), keyed("opt", self.__value, get_settings().admin_token)]))

    def may_be_called(self, codes: set[int]) -> bool:
        """An ordinary phone in one of the allowed countries: the only kind we text or call."""
        try:
            num = phonenumbers.parse(self.__value, None)
        except phonenumbers.NumberParseException:
            return False
        if not phonenumbers.is_valid_number(num) or num.country_code not in codes:
            return False
        regions = _REGIONS.get(num.country_code)
        return ((regions is None or phonenumbers.region_code_for_number(num) in regions)
                and phonenumbers.number_type(num) in _ORDINARY)

    def __str__(self) -> str:
        return self.masked

    def __repr__(self) -> str:
        return f"PhoneNumber({self.masked})"

    def __format__(self, spec: str) -> str:
        return format(self.masked, spec)

    def __bool__(self) -> bool:
        return bool(self.__value)

    def __eq__(self, other) -> bool:
        if isinstance(other, PhoneNumber):
            other = other.e164
        if not isinstance(other, str):
            return NotImplemented
        return hmac.compare_digest(self.__value.encode(), other.encode())

    def __hash__(self) -> int:
        return hash(("PhoneNumber", self.__value))


class CallerWords:
    """What the caller said. Prints as a word count; .text is the one explicit way out
    (for the model and the consent check), so transcripts can't leak through logs."""

    __slots__ = ("__value",)

    def __init__(self, text: str | None):
        self.__value = "" if text is None else str(text)

    @property
    def text(self) -> str:
        return self.__value

    @property
    def words(self) -> int:
        return len(self.__value.split())

    def __str__(self) -> str:
        return f"<caller words: {self.words}>"

    __repr__ = __str__

    def __format__(self, spec: str) -> str:
        return format(str(self), spec)

    def __bool__(self) -> bool:
        return bool(self.__value.strip())
