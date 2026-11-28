"""Settings: the environment of the container, then the configuration administrators save in Sonara."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    journal_days: int = 14
    catalog_file: str = "catalog.json"
    port: int = 8080

    @classmethod
    def from_env(cls) -> Settings:
        return cls(data_dir=Path(os.environ.get("JOURNAL_DATA_DIR", "/data")),
                   port=int(os.environ.get("JOURNAL_PORT", "8080")))  # fmt: skip

    def with_config(self, config: dict[str, Any]) -> Settings:
        """Apply the module configuration from Sonara (validated there against config_schema)."""
        days = config.get("journal_days", self.journal_days)
        catalog = str(config.get("catalog_file") or self.catalog_file)
        return Settings(data_dir=self.data_dir, journal_days=max(1, min(int(days), 90)), catalog_file=catalog,
                        port=self.port)  # fmt: skip

    @property
    def catalog_path(self) -> Path | None:
        """The catalog file, only inside the data directory."""
        root = self.data_dir.resolve()
        path = (root / self.catalog_file).resolve()
        return path if path.is_relative_to(root) else None
