"""The journal: plays per person and day, newly discovered tracks, and pinned tracks, kept in one JSON file."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from sonara_sdk import HookEvent

KEEP_DAYS = 90
MAX_PINS = 100


class Journal:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.data: dict[str, Any] = {"plays": {}, "discovered": {}, "pins": {}}
        if path.exists():
            # A damaged file starts a new journal instead of stopping the module.
            with contextlib.suppress(ValueError):
                self.data.update(json.loads(path.read_text(encoding="utf-8")))

    # --- hooks -------------------------------------------------------------------------------------------------
    def on_playback_completed(self, event: HookEvent) -> None:
        """Count plays that Sonara counted (skips and short previews are ignored)."""
        track_id = event.payload.get("track_id")
        if not event.user_id or not track_id or not event.payload.get("counted"):
            return
        day = _day(event.ts)
        with self._lock:
            days = self.data["plays"].setdefault(event.user_id, {})
            counts = days.setdefault(day, {})
            counts[str(track_id)] = counts.get(str(track_id), 0) + 1
            self._trim()
            self._save()

    def on_track_discovered(self, event: HookEvent) -> None:
        track_id = event.payload.get("track_id")
        if not track_id:
            return
        with self._lock:
            self.data["discovered"][str(track_id)] = _day(event.ts)
            self._trim()
            self._save()

    # --- pins --------------------------------------------------------------------------------------------------
    def pin(self, user_id: str, track_ids: list[str]) -> int:
        with self._lock:
            pins: list[str] = self.data["pins"].setdefault(user_id, [])
            added = [t for t in track_ids if t not in pins]
            pins[:0] = added
            del pins[MAX_PINS:]
            self._save()
        return len(added)

    def unpin(self, user_id: str, track_ids: list[str]) -> int:
        with self._lock:
            pins: list[str] = self.data["pins"].get(user_id, [])
            kept = [t for t in pins if t not in track_ids]
            removed = len(pins) - len(kept)
            self.data["pins"][user_id] = kept
            self._save()
        return removed

    # --- reading -----------------------------------------------------------------------------------------------
    def day(self, user_id: str, day: str) -> Counter[str]:
        return Counter(self.data["plays"].get(user_id, {}).get(day, {}))

    def days(self, user_id: str, count: int, today: date | None = None) -> list[tuple[str, int, str | None]]:
        """``(day, plays, most played track)`` for the last ``count`` days, newest first."""
        today = today or datetime.now(UTC).date()
        out = []
        for offset in range(count):
            day = (today - timedelta(days=offset)).isoformat()
            plays = self.day(user_id, day)
            top = plays.most_common(1)[0][0] if plays else None
            out.append((day, sum(plays.values()), top))
        return out

    def pins(self, user_id: str) -> list[str]:
        return list(self.data["pins"].get(user_id, []))

    def discovered_since(self, day: str) -> int:
        return sum(1 for seen in self.data["discovered"].values() if seen >= day)

    # --- storage -----------------------------------------------------------------------------------------------
    def _trim(self) -> None:
        cutoff = (datetime.now(UTC).date() - timedelta(days=KEEP_DAYS)).isoformat()
        for days in self.data["plays"].values():
            for day in [d for d in days if d < cutoff]:
                del days[day]
        self.data["discovered"] = {t: d for t, d in self.data["discovered"].items() if d >= cutoff}

    def _save(self) -> None:
        """Write atomically, so a crash never leaves half a file."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".journal-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(self.data, handle)
        os.replace(tmp, self.path)


def _day(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(UTC).date().isoformat()
    except ValueError:
        return datetime.now(UTC).date().isoformat()
