"""Two short sounds, made here with arithmetic, so there is no recording whose rights belong to someone else.
Twilio fetches them by their address (ConversationRelay's "play" message) and keeps a copy."""
import io
import math
import struct
import wave
from functools import lru_cache

from fastapi import APIRouter, Response

router = APIRouter()
RATE = 8000                                   # what a phone line carries
NOTES = ((0.0, 659.3), (0.11, 987.8))         # E5, then B5: rising, like "done"
LENGTH_S, PEAK = 0.38, 9000


def _wav(frames: list[int]) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(struct.pack(f"<{len(frames)}h", *frames))
    return out.getvalue()


def _reply(sound: bytes) -> Response:
    return Response(sound, media_type="audio/wav", headers={"Cache-Control": "public, max-age=86400",
                                                            "X-Content-Type-Options": "nosniff"})


@lru_cache
def saved() -> bytes:
    n = int(RATE * LENGTH_S)
    frames = []
    for i in range(n):
        t, v = i / RATE, 0.0
        for start, hz in NOTES:
            if t >= start:
                u = t - start
                v += min(1.0, u / 0.006) * math.exp(-u * 13) * (math.sin(2 * math.pi * hz * u) + 0.25 * math.sin(4 * math.pi * hz * u))
        v *= min(1.0, (n - 1 - i) / (RATE * 0.03))                  # to silence, without a click
        frames.append(int(PEAK * max(-1.3, min(1.3, v))))
    return _wav(frames)


@lru_cache
def ring() -> bytes:
    """What a caller in the US hears while a phone rings: 440 and 480 hertz together."""
    n, edge = int(RATE * 1.4), RATE * 0.04
    return _wav([int(3200 * min(1.0, i / edge, (n - 1 - i) / edge)
                     * (math.sin(2 * math.pi * 440 * i / RATE) + math.sin(2 * math.pi * 480 * i / RATE))) for i in range(n)])


@router.api_route("/sounds/ring.wav", methods=["GET", "HEAD"])
async def ring_wav():
    return _reply(ring())


@router.api_route("/sounds/saved.wav", methods=["GET", "HEAD"])
async def saved_wav():
    return _reply(saved())
