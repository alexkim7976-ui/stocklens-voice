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

from app.config import get_settings
from app.logutil import mask_phone


class PhoneNumber:
    """A phone number that never prints itself. Use .e164 to dial, .masked to log."""

    __slots__ = ("__value",)

    def __init__(self, number: str | None):
        self.__value = "" if number is None else str(number)

    @property
    def e164(self) -> str:
        """The real number, for the one boundary that needs it (Twilio's dial API)."""
        return self.__value

    @property
    def masked(self) -> str:
        return mask_phone(self.__value)

    def rate_key(self, prefix: str) -> str:
        """A rate-limit key holding a keyed hash, never the number. Stable across restarts;
        changing ADMIN_TOKEN restarts the per-caller daily counts."""
        secret = f"rate-key:{get_settings().admin_token}".encode()
        digest = hmac.new(secret, self.__value.encode(), hashlib.sha256).hexdigest()[:32]
        return f"{prefix}:{digest}"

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
