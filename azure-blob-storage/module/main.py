"""Azure Blob Storage: a Sonara storage adapter for Azure Blob Storage containers.

Run it with ``python -m module.main``. Sonara registers it from ``http://azure-blob-storage:8080/manifest.json``; an
administrator grants ``storage:adapter``, then adds a storage location with the Azure Blob Storage adapter (Settings, Storage).
Each location's account, container and key or SAS token arrive with every call, so one module serves any number of locations.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx
from sonara_sdk import Module, StorageError
from sonara_sdk.log import configure_logging

from module.azure import AzureBlobStorage

ROOT = Path(__file__).resolve().parent.parent
OPERATIONS = ("test", "list", "head", "read", "write", "copy", "delete", "usage")
logger = logging.getLogger("azure-blob-storage")


def load_manifest() -> dict[str, Any]:
    return json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))


class Tracked:
    """Counts calls and failures for the health answer (error codes only: messages never leave the module twice)."""

    def __init__(self, inner: Any, stats: dict[str, Any]) -> None:
        self._inner, self._stats = inner, stats

    def __getattr__(self, name: str) -> Any:
        target = getattr(self._inner, name)
        if name not in OPERATIONS:
            return target

        def call(*args: Any, **kwargs: Any) -> Any:
            self._stats["calls"] += 1
            try:
                return target(*args, **kwargs)
            except Exception as exc:
                self._stats["failures"] += 1
                code = exc.code if isinstance(exc, StorageError) else "error"
                self._stats["last_failure"] = {"operation": name, "code": code, "at": int(time.time())}
                logger.info("storage call failed", extra={"operation": name, "code": code})
                raise

        return call


def create_module(transport: httpx.BaseTransport | None = None, *, copy_wait_s: float = 25.0) -> Module:
    manifest = load_manifest()
    module = Module(manifest["id"], version=manifest["version"], manifest=manifest)
    stats: dict[str, Any] = {"calls": 0, "failures": 0, "last_failure": None}
    spec = manifest["storage"]["providers"][0]
    module.storage_provider(spec["key"], Tracked(AzureBlobStorage(transport, copy_wait_s=copy_wait_s), stats), name=spec["name"],
                            description=spec["description"], config_schema=spec["config_schema"],
                            capabilities=spec["capabilities"], max_object_mb=spec["max_object_mb"])  # fmt: skip

    @module.health
    def health() -> dict[str, Any]:
        return {"status": "ok", "version": manifest["version"], **stats}

    return module


def main() -> None:
    configure_logging()
    create_module().serve(port=int(os.environ.get("AZURE_BLOB_STORAGE_PORT", "8080")))


if __name__ == "__main__":
    main()
