"""Asking Shazam about an audio clip through ShazamIO, and turning its answer into Sonara recognition candidates.

ShazamIO computes Shazam's signature from the audio locally (``shazamio_core``) and sends only that signature to
Shazam's unofficial endpoint. Shazam gives no score, so every answer gets the configured confidence.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import Any

Answer = dict[str, Any]
Recognize = Callable[[bytes, str, str, float | None], Awaitable[Answer]]

STRICT_SKEW = 1e-3  # ShazamIO's measurement: rejects most wrong answers and few right ones
_ISRC = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}\d{7}$")
_EDITION = re.compile(r"\s+-\s+(Single|EP)$")


class ShazamUnavailable(Exception):
    """Shazam couldn't be reached or refused the request; Sonara skips the module for this clip."""


async def shazamio_recognize(clip: bytes, language: str, country: str, max_skew: float | None) -> Answer:
    from shazamio import Shazam

    async with Shazam(language=language, endpoint_country=country) as shazam:
        return await shazam.recognize(clip, max_skew=max_skew)


def recognize(clip: bytes, *, language: str, country: str, max_skew: float | None,
              backend: Recognize = shazamio_recognize, timeout_s: float = 15.0) -> Answer:  # fmt: skip
    async def run() -> Answer:
        return await asyncio.wait_for(backend(clip, language, country, max_skew), timeout_s)

    try:
        return asyncio.run(run())
    except (TimeoutError, OSError) as exc:
        raise ShazamUnavailable(f"Shazam didn't answer ({type(exc).__name__})") from exc
    except Exception as exc:  # ShazamIO raises its own errors for refusals and bad responses
        raise ShazamUnavailable(f"Shazam refused the request: {str(exc)[:200]}") from exc


def _text(value: Any, limit: int = 500) -> str | None:
    return value.strip()[:limit] if isinstance(value, str) and value.strip() else None


def candidates(answer: Answer, score: float) -> list[dict[str, Any]]:
    """Sonara candidates from a Shazam answer: none when it found nothing."""
    track = answer.get("track")
    if not isinstance(track, dict) or not answer.get("matches"):
        return []
    title, artist = _text(track.get("title")), _text(track.get("subtitle"))
    if not title or not artist:
        return []
    item: dict[str, Any] = {"score": round(score, 3), "title": title, "artist": artist}
    for section in track.get("sections") or []:
        if isinstance(section, dict) and section.get("type") == "SONG":
            meta = {m.get("title"): m.get("text") for m in section.get("metadata") or [] if isinstance(m, dict)}
            album = _text(meta.get("Album"))
            if album:
                item["album"] = _EDITION.sub("", album)
    isrc = (_text(track.get("isrc"), 15) or "").upper()
    if _ISRC.match(isrc):
        item["isrc"] = isrc
    url = _text(track.get("url"), 300)
    if url and url.startswith("https://www.shazam.com/"):
        item["link"] = url
    return [item]
