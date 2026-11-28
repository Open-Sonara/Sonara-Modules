"""The module end to end through the SDK's harness, with Shazam replaced by a recorded answer."""

from __future__ import annotations

import base64
from typing import Any

import pytest
from sonara_sdk import Manifest
from sonara_sdk.testing import SonaraHarness

from module import shazam
from module.main import create_module, load_manifest
from module.settings import Settings

# The shape of a real answer (trimmed): ShazamIO's recognize() on a Creative Commons track.
ANSWER: dict[str, Any] = {
    "matches": [{"id": "893992250", "offset": 61.2, "timeskew": 0.0002, "frequencyskew": 0.0001}],
    "track": {
        "key": "893992250", "title": "Paper Waltz", "subtitle": "Clara Moon", "isrc": "gbxyz1900001",
        "url": "https://www.shazam.com/track/893992250/paper-waltz",
        "sections": [{"type": "SONG", "metadata": [{"title": "Album", "text": "Lanterns - Single"},
                                                   {"title": "Released", "text": "2019"}]}],
    },
}  # fmt: skip


class FakeShazam:
    def __init__(self) -> None:
        self.calls: list[tuple[bytes, str, str, float | None]] = []
        self.answer: dict[str, Any] = ANSWER
        self.fail: Exception | None = None

    async def __call__(self, clip: bytes, language: str, country: str, max_skew: float | None) -> dict[str, Any]:
        self.calls.append((clip, language, country, max_skew))
        if self.fail is not None:
            raise self.fail
        return self.answer


@pytest.fixture
def fake() -> FakeShazam:
    return FakeShazam()


def harness(fake: FakeShazam, config: dict[str, Any] | None = None) -> SonaraHarness:
    return SonaraHarness(create_module(Settings(), backend=fake), config=config or {})


def audio(data: bytes = b"ID3-clip") -> dict[str, Any]:
    return {"format": "mp3", "data": base64.b64encode(data).decode(), "duration_s": 15.0}


def test_manifest_is_valid() -> None:
    manifest = load_manifest()
    assert Manifest.from_dict(manifest).check() == []
    assert manifest["permissions"] == ["recognition:audio"] and manifest["capabilities"] == ["recognition_provider"]


def test_library_and_microphone_clips(fake: FakeShazam) -> None:
    h = harness(fake)
    status, body = h.call("POST", "/recognition/identify", {"source": "library", "duration_s": 213.0,
                                                            "fingerprint": "AAAA", "checksum": "ab", "audio": audio()})  # fmt: skip
    assert status == 200
    assert body == {"candidates": [{"score": 0.85, "title": "Paper Waltz", "artist": "Clara Moon", "album": "Lanterns",
                                    "isrc": "GBXYZ1900001", "link": "https://www.shazam.com/track/893992250/paper-waltz"}]}  # fmt: skip
    assert fake.calls[-1] == (b"ID3-clip", "en-US", "GB", shazam.STRICT_SKEW)  # library answers are filtered by skew

    status, body = h.call("POST", "/recognition/identify", {"source": "microphone", "audio": audio(b"ID3-mic")})
    assert status == 200 and body["candidates"][0]["title"] == "Paper Waltz"
    assert fake.calls[-1] == (b"ID3-mic", "en-US", "GB", None)  # microphone recordings never are


def test_configuration(fake: FakeShazam) -> None:
    h = harness(fake, {"library": False, "score": 0.7, "strict": False, "language": "de-DE", "country": "AT"})
    assert h.call("POST", "/recognition/identify", {"source": "library", "audio": audio()})[1] == {"candidates": []}
    assert fake.calls == []  # library tracks aren't sent when that's switched off
    body = h.call("POST", "/recognition/identify", {"source": "microphone", "audio": audio()})[1]
    assert body["candidates"][0]["score"] == 0.7 and fake.calls[-1][1:] == ("de-DE", "AT", None)
    assert Settings().with_config({"score": 5, "language": "<script>", "country": "x"}) == Settings(score=0.95)


def test_nothing_found_no_audio_and_failures(fake: FakeShazam) -> None:
    h = harness(fake)
    # Fingerprints alone (recognition:audio not granted) can't be used: nothing is sent to Shazam.
    assert h.call("POST", "/recognition/identify", {"source": "library", "fingerprint": "AAAA"})[1] == {
        "candidates": []
    }
    assert fake.calls == []
    fake.answer = {"matches": [], "tagid": "x"}
    assert h.call("POST", "/recognition/identify", {"source": "microphone", "audio": audio()})[1] == {"candidates": []}
    fake.answer = {"matches": [{"id": "1"}], "track": {"title": "No artist"}}
    assert h.call("POST", "/recognition/identify", {"source": "microphone", "audio": audio()})[1] == {"candidates": []}
    # Shazam refusing or not answering is a module error, so Sonara skips the module for this clip.
    fake.fail = RuntimeError("429 Too Many Requests")
    status, body = h.call("POST", "/recognition/identify", {"source": "microphone", "audio": audio()})
    assert status == 500 and "429" in body["error"]
    assert (h.health()["asked"], h.health()["found"], h.health()["failed"]) == (3, 0, 1)


def test_candidates_are_sanitized() -> None:
    answer = {"matches": [{}], "track": {"title": " T ", "subtitle": "A", "isrc": "not-an-isrc",
                                         "url": "http://evil.example/track"}}  # fmt: skip
    assert shazam.candidates(answer, 0.9) == [{"score": 0.9, "title": "T", "artist": "A"}]
