"""Settings: the container's environment, then the configuration administrators save in Sonara."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from typing import Any


@dataclass(frozen=True)
class Settings:
    library: bool = True
    score: float = 0.85
    strict: bool = True
    language: str = "en-US"
    country: str = "GB"
    port: int = 8080

    @classmethod
    def from_env(cls) -> Settings:
        return cls(port=int(os.environ.get("SHAZAM_PORT", "8080")))

    def with_config(self, config: dict[str, Any]) -> Settings:
        """Apply the module configuration from Sonara (validated there against config_schema)."""
        language = str(config.get("language") or self.language)
        country = str(config.get("country") or self.country)
        return replace(
            self,
            library=bool(config.get("library", self.library)),
            score=max(0.5, min(float(config.get("score", self.score)), 0.95)),
            strict=bool(config.get("strict", self.strict)),
            language=language if re.fullmatch(r"[a-z]{2}(-[A-Z]{2})?", language) else self.language,
            country=country if re.fullmatch(r"[A-Z]{2}", country) else self.country,
        )
