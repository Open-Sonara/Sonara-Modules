"""Listening Journal: wires the journal, the catalog and the pages into a Sonara module service.

Run it with ``python -m module.main``. Sonara registers it from ``http://journal:8080/manifest.json``.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sonara_sdk import Module, ui
from sonara_sdk.log import configure_logging
from sonara_sdk.module import NotFound, Request

from module.hooks import Journal
from module.provider import Catalog
from module.settings import Settings

ROOT = Path(__file__).resolve().parent.parent
logger = logging.getLogger("journal")


def load_manifest() -> dict[str, Any]:
    """``manifest.json`` with the interface extensions from ``frontend/extension.json``."""
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    manifest["frontend"] = json.loads((ROOT / "frontend" / "extension.json").read_text(encoding="utf-8"))
    return manifest


def create_module(settings: Settings | None = None) -> Module:
    settings = settings or Settings.from_env()
    manifest = load_manifest()
    module = Module(manifest["id"], version=manifest["version"], manifest=manifest)
    journal = Journal(settings.data_dir / "journal.json")
    state: dict[str, Any] = {"settings": settings, "catalog": Catalog(settings.catalog_path)}

    def apply(config: dict[str, Any]) -> None:
        state["settings"] = settings.with_config(config)
        state["catalog"] = Catalog(state["settings"].catalog_path)

    @module.on_activate
    def activated(body: dict[str, Any]) -> None:
        apply(dict(body.get("config") or {}))
        logger.info("activated", extra={"granted": body.get("granted")})

    module.on_configure(apply)

    module.on("playback.completed")(journal.on_playback_completed)
    module.on("track.discovered")(journal.on_track_discovered)

    @module.ui("/cards/today")
    def today(request: Request) -> dict[str, Any]:
        if not request.user_id:
            return ui.page(None, ui.text("Open this card while signed in to see your listening."))
        day = datetime.now(UTC).date()
        plays = journal.day(request.user_id, day.isoformat())
        week = journal.discovered_since((day - timedelta(days=6)).isoformat())
        blocks = [ui.stats(("Plays today", str(sum(plays.values()))), ("Different tracks", str(len(plays))),
                           ("New in the library", str(week), "last 7 days"))]  # fmt: skip
        if plays:
            blocks += [ui.heading("Most played today"), ui.tracks(*[t for t, _ in plays.most_common(5)])]
        else:
            blocks.append(ui.text("Nothing yet today. Plays appear here when you share your activity with modules."))
        return ui.page("Today's listening", *blocks, refresh_s=300)

    @module.ui("/pages/journal")
    def page(request: Request) -> dict[str, Any]:
        if not request.user_id:
            return ui.page("Listening journal", ui.text("Sign in to see your journal."))
        days = journal.days(request.user_id, state["settings"].journal_days)
        tops = [top for _, _, top in days if top]
        blocks: list[dict[str, Any]] = [
            ui.heading(f"The last {len(days)} days"),
            ui.table(["Day", "Plays"], [[day, str(plays)] for day, plays, _ in days]),
        ]
        if tops:
            blocks += [ui.heading("Most played each day"), ui.tracks(*dict.fromkeys(tops))]
        pins = journal.pins(request.user_id)
        blocks += [ui.divider(), ui.heading("Pinned")]
        blocks.append(ui.tracks(*pins) if pins else ui.text("Pin tracks from their menu with “Pin to journal”."))
        return ui.page("Listening journal", *blocks)

    @module.action("pin")
    def pin(request: Request) -> dict[str, Any]:
        ids = [str(t) for t in request.body.get("target_ids") or []]
        if not request.user_id or not ids:
            return ui.result("Nothing to pin.")
        added = journal.pin(request.user_id, ids)
        return ui.result(f"Pinned {added} track{'s' if added != 1 else ''}." if added else "Already pinned.")

    @module.action("unpin")
    def unpin(request: Request) -> dict[str, Any]:
        ids = [str(t) for t in request.body.get("target_ids") or []]
        removed = journal.unpin(request.user_id, ids) if request.user_id else 0
        return ui.result(f"Unpinned {removed} track{'s' if removed != 1 else ''}." if removed else "It wasn't pinned.")

    @module.provider("search_tracks")
    def search(request: Request) -> dict[str, Any]:
        return {"tracks": state["catalog"].search(str(request.body.get("query") or ""),
                                                  int(request.body.get("limit") or 10))}  # fmt: skip

    @module.provider("get_track")
    def get_track(request: Request) -> dict[str, Any]:
        track = state["catalog"].get(str(request.body.get("id") or ""))
        if track is None:
            raise NotFound("no such track in the catalog")
        return {"track": track}

    @module.health
    def health() -> dict[str, Any]:
        catalog = state["catalog"]
        if catalog.path is None:
            return {"status": "degraded", "message": "The catalog file must be inside the data directory."}
        return {"status": "ok", "message": f"{len(catalog.tracks())} tracks in the catalog"}

    return module


def main() -> None:
    configure_logging()
    settings = Settings.from_env()
    logger.info("starting", extra={"port": settings.port, "data_dir": str(settings.data_dir)})
    create_module(settings).serve(port=settings.port)


if __name__ == "__main__":
    main()
