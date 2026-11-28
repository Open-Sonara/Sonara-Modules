"""A music service backed by a JSON file: Sonara searches it and looks tracks up through the provider interface.

The file is a list of tracks in the module's data directory, for example a list exported from somewhere else:

    [{"id": "1", "title": "Open Road", "artists": ["Highway Band"], "album": "Somewhere", "duration_ms": 215000,
      "isrc": "USABC2600001", "url": "https://example.org/tracks/1"}]

Entries without an id, a title or an artist are skipped, as are addresses that aren't https.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)
FIELDS = ("id", "title", "artists", "album", "duration_ms", "isrc", "explicit", "release_year", "url", "artwork_url")


class Catalog:
    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._mtime: float | None = None
        self._tracks: list[dict[str, Any]] = []

    def tracks(self) -> list[dict[str, Any]]:
        """The catalog, reloaded when the file changes. A missing file is an empty catalog."""
        if self.path is None or not self.path.is_file():
            self._tracks, self._mtime = [], None
            return []
        mtime = self.path.stat().st_mtime
        if mtime != self._mtime:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except ValueError:
                logger.warning("the catalog file isn't valid JSON", extra={"path": str(self.path)})
                raw = []
            self._tracks = [t for t in (_clean(item) for item in raw if isinstance(item, dict)) if t is not None]
            self._mtime = mtime
        return self._tracks

    def search(self, query: str, limit: int) -> list[dict[str, Any]]:
        words = query.casefold().split()
        if not words:
            return []
        hits = []
        for track in self.tracks():
            haystack = " ".join([track["title"], *track["artists"], str(track.get("album") or "")]).casefold()
            if all(word in haystack for word in words):
                hits.append(track)
        return hits[: max(1, min(limit, 50))]

    def get(self, track_id: str) -> dict[str, Any] | None:
        return next((t for t in self.tracks() if t["id"] == track_id), None)


def _clean(item: dict[str, Any]) -> dict[str, Any] | None:
    artists = item.get("artists")
    if isinstance(artists, str):
        artists = [artists]
    if not item.get("id") or not item.get("title") or not isinstance(artists, list) or not artists:
        return None
    track = {k: item[k] for k in FIELDS if item.get(k) is not None}
    track["id"], track["title"] = str(item["id"]), str(item["title"])
    track["artists"] = [str(a) for a in artists if a][:10]
    for key in ("url", "artwork_url"):
        if key in track and not str(track[key]).startswith("https://"):
            del track[key]
    return track
