"""Make streamed LLM text safe to speak.

Tokens arrive in arbitrary chunks, so a URL or a markdown marker can be split across
chunks. We hold back the trailing partial word until we see whitespace, then clean
complete words. Spaces between words are preserved.
"""
import re

_URL = re.compile(r"(https?://|www\.)\S+", re.IGNORECASE)
_MD = re.compile(r"[*_#`>\[\]|~]")
_SPACES = re.compile(r"[ \t]{2,}")


def clean(text: str) -> str:
    text = _URL.sub("", text)
    text = _MD.sub("", text)
    text = text.replace("\n", " ")
    return _SPACES.sub(" ", text)


class SpeechFilter:
    def __init__(self) -> None:
        self._buf = ""

    def feed(self, chunk: str) -> str:
        self._buf += chunk
        cut = max(self._buf.rfind(" "), self._buf.rfind("\n"))
        if cut < 0:
            return ""
        ready, self._buf = self._buf[: cut + 1], self._buf[cut + 1:]
        return clean(ready)

    def flush(self) -> str:
        out, self._buf = clean(self._buf), ""
        return out
