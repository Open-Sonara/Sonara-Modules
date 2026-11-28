"""Shazam recognition (unofficial): a Sonara recognition module built on ShazamIO.

Run it with ``python -m module.main``. Sonara registers it from ``http://shazam:8080/manifest.json``; an
administrator grants ``recognition:audio`` so Sonara sends it audio clips. Without that grant Sonara sends only
fingerprints, which Shazam can't use, and the module answers that it found nothing.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from sonara_sdk import Module
from sonara_sdk.log import configure_logging
from sonara_sdk.module import Request

from module import shazam
from module.settings import Settings

ROOT = Path(__file__).resolve().parent.parent
logger = logging.getLogger("shazam")


class ShazamFailed(Exception):
    """Shazam couldn't answer; the module replies 500 and Sonara skips it for this clip."""


def load_manifest() -> dict[str, Any]:
    return json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))


def create_module(settings: Settings | None = None, backend: shazam.Recognize = shazam.shazamio_recognize) -> Module:
    manifest = load_manifest()
    module = Module(manifest["id"], version=manifest["version"], manifest=manifest)
    state: dict[str, Any] = {"settings": settings or Settings.from_env(), "asked": 0, "found": 0, "failed": 0}

    def apply(config: dict[str, Any]) -> None:
        state["settings"] = state["settings"].with_config(config)

    @module.on_activate
    def activated(body: dict[str, Any]) -> None:
        apply(dict(body.get("config") or {}))
        granted = list(body.get("granted") or [])
        if "recognition:audio" not in granted:
            logger.warning("recognition:audio isn't granted: Sonara won't send audio, so nothing can be identified")
        logger.info("activated", extra={"granted": granted})

    module.on_configure(apply)

    @module.recognize
    def identify(request: Request) -> dict[str, Any]:
        settings: Settings = state["settings"]
        source = request.body.get("source", "library")
        clip = request.audio()
        if clip is None or (source == "library" and not settings.library):
            return {"candidates": []}
        state["asked"] += 1
        skew = shazam.STRICT_SKEW if settings.strict and source == "library" else None
        try:
            answer = shazam.recognize(clip, language=settings.language, country=settings.country, max_skew=skew,
                                      backend=backend)  # fmt: skip
        except shazam.ShazamUnavailable as exc:
            state["failed"] += 1
            logger.warning("shazam failed", extra={"reason": str(exc), "source": source})
            raise ShazamFailed(str(exc)) from exc
        found = shazam.candidates(answer, settings.score)
        state["found"] += bool(found)
        logger.info("identified" if found else "no match", extra={"source": source})
        return {"candidates": found}

    @module.health
    def health() -> dict[str, Any]:
        return {"status": "ok", "version": manifest["version"], "asked": state["asked"], "found": state["found"],
                "failed": state["failed"]}  # fmt: skip

    return module


def main() -> None:
    configure_logging()
    settings = Settings.from_env()
    create_module(settings).serve(port=settings.port)


if __name__ == "__main__":
    main()
