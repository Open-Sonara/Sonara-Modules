"""The module end to end through the SDK's harness: activation, hooks, pages, actions, provider and health."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sonara_sdk import Manifest
from sonara_sdk.testing import SonaraHarness

from module.main import create_module, load_manifest
from module.settings import Settings

NOW = datetime.now(UTC).isoformat()
USER = "6f1c2a1e-0000-4000-8000-000000000001"
TRACKS = [f"00000000-0000-4000-8000-00000000000{i}" for i in range(1, 4)]


@pytest.fixture
def harness(tmp_path: Path) -> SonaraHarness:
    (tmp_path / "catalog.json").write_text(json.dumps([
        {"id": "1", "title": "Open Road", "artists": ["Highway Band"], "album": "Somewhere", "url": "https://example.org/1"},
        {"id": "2", "title": "Night Drive", "artists": "Neon Coast", "artwork_url": "http://insecure.example/a.jpg"},
        {"title": "no id", "artists": ["x"]},
    ]), encoding="utf-8")  # fmt: skip
    module = create_module(Settings(data_dir=tmp_path))
    return SonaraHarness(module, config={"journal_days": 3})


def play(harness: SonaraHarness, track_id: str, *, counted: bool = True) -> None:
    status, _ = harness.hook("playback.completed", {"track_id": track_id, "played_ms": 200_000, "counted": counted,
                                                    "skipped": not counted}, user_id=USER)  # fmt: skip
    assert status == 200


def test_manifest_is_valid() -> None:
    manifest = load_manifest()
    assert Manifest.from_dict(manifest).check() == []
    assert manifest["frontend"]["dashboard_cards"][0]["source"] == "/cards/today"


def test_journal_card_and_page(harness: SonaraHarness, tmp_path: Path) -> None:
    play(harness, TRACKS[0])
    play(harness, TRACKS[0])
    play(harness, TRACKS[1])
    play(harness, TRACKS[2], counted=False)  # a skip isn't a play
    assert harness.hook("track.discovered", {"track_id": TRACKS[2], "file": "a.flac"})[0] == 200

    card = harness.ui("/cards/today", user_id=USER)
    stats = {s["label"]: s["value"] for s in card["blocks"][0]["items"]}
    assert stats == {"Plays today": "3", "Different tracks": "2", "New in the library": "1"}
    assert card["blocks"][2] == {"type": "tracks", "track_ids": [TRACKS[0], TRACKS[1]]}
    # Other people see their own journal, and signed-out views get a hint instead of data.
    assert harness.ui("/cards/today", user_id="someone-else")["blocks"][0]["items"][0]["value"] == "0"
    assert harness.ui("/cards/today")["blocks"][0]["type"] == "text"

    page = harness.ui("/pages/journal", user_id=USER)
    table = next(b for b in page["blocks"] if b["type"] == "table")
    assert len(table["rows"]) == 3 and table["rows"][0][1] == "3"  # journal_days from the configuration
    # The journal survives a restart.
    again = SonaraHarness(create_module(Settings(data_dir=tmp_path)))
    assert again.ui("/cards/today", user_id=USER)["blocks"][0]["items"][0]["value"] == "3"


def test_pins(harness: SonaraHarness) -> None:
    assert (
        harness.call("POST", "/actions/pin", {"target_ids": TRACKS[:2]}, user_id=USER)[1]["message"]
        == "Pinned 2 tracks."
    )
    assert (
        harness.call("POST", "/actions/pin", {"target_ids": TRACKS[:1]}, user_id=USER)[1]["message"]
        == "Already pinned."
    )
    page = harness.ui("/pages/journal", user_id=USER)
    assert page["blocks"][-1] == {"type": "tracks", "track_ids": TRACKS[:2]}
    assert (
        harness.call("POST", "/actions/unpin", {"target_ids": TRACKS[:1]}, user_id=USER)[1]["message"]
        == "Unpinned 1 track."
    )


def test_catalog_provider_and_health(harness: SonaraHarness, tmp_path: Path) -> None:
    status, found = harness.call("POST", "/provider/search_tracks", {"query": "road highway", "limit": 5})
    assert status == 200 and [t["id"] for t in found["tracks"]] == ["1"]
    status, track = harness.call("POST", "/provider/get_track", {"id": "2"})
    assert status == 200 and track["track"]["artists"] == ["Neon Coast"] and "artwork_url" not in track["track"]
    assert harness.call("POST", "/provider/get_track", {"id": "nope"})[0] == 404
    assert harness.health() == {"version": "1.0.0", "status": "ok", "message": "2 tracks in the catalog"}
    # The catalog file can't point outside the data directory.
    assert harness.call("POST", "/configure", {"config": {"catalog_file": "../../etc/passwd"}})[0] == 200
    assert harness.health()["status"] == "degraded"


def test_requests_must_be_signed(harness: SonaraHarness) -> None:
    assert harness.call("POST", "/hooks", {"type": "playback.completed"}, signed=False)[0] == 401
    assert harness.module.handle("GET", "/manifest.json", {}, b"")[1]["id"] == "io.github.open-sonara.journal"
