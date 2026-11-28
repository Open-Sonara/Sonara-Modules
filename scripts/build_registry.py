"""Build the official module directory (registry.json) from the release manifests in this repository.

    python scripts/build_registry.py --release listening-journal   # freeze the module's current manifest as a release
    python scripts/build_registry.py                               # rebuild registry.json from every release
    python scripts/build_registry.py --check                       # fail if registry.json is out of date

A release is ``<module>/releases/<version>/manifest.json``: the module's ``manifest.json`` with its
``frontend/extension.json`` merged in, exactly as Sonara receives it. Releases are never changed after they're
published (the directory lists their SHA-256 checksums), so ``--release`` refuses to overwrite one.

After rebuilding, sign the index (``sonara-registry sign registry.json --key …``) and commit registry.json together
with registry.json.sig. Sonara refuses an index whose signature doesn't match when its key is configured.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
REPO = "https://github.com/Open-Sonara/Sonara-Modules"
RAW = "https://raw.githubusercontent.com/Open-Sonara/Sonara-Modules/main"
SEMVER_KEY = lambda v: tuple(int(p) for p in v.split("-")[0].split("+")[0].split("."))  # noqa: E731


def modules() -> list[Path]:
    return sorted(p.parent for p in ROOT.glob("*/manifest.json"))


def current_manifest(folder: Path) -> dict[str, Any]:
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    extension = folder / "frontend" / "extension.json"
    if extension.exists():
        manifest["frontend"] = json.loads(extension.read_text(encoding="utf-8"))
    return manifest


def release(folder: Path) -> Path:
    manifest = current_manifest(folder)
    target = folder / "releases" / manifest["version"] / "manifest.json"
    if target.exists():
        raise SystemExit(f"{target.relative_to(ROOT)} exists; bump the version in manifest.json first")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes((json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return target


def entry(folder: Path) -> dict[str, Any] | None:
    releases = []
    for path in sorted((folder / "releases").glob("*/manifest.json"), key=lambda p: SEMVER_KEY(p.parent.name), reverse=True):
        raw = path.read_bytes()
        manifest = json.loads(raw)
        if manifest.get("version") != path.parent.name:
            raise SystemExit(f"{path.relative_to(ROOT)}: version {manifest.get('version')} doesn't match its folder")
        item = {
            "version": manifest["version"],
            "manifest_url": f"{RAW}/{path.relative_to(ROOT).as_posix()}",
            "manifest_sha256": hashlib.sha256(raw).hexdigest(),
            "sonara_api_version": str(manifest.get("sonara_api_version", "1")),
            "minimum_sonara_version": manifest.get("minimum_sonara_version", "0.1.0"),
        }
        if manifest.get("maximum_sonara_version"):
            item["maximum_sonara_version"] = manifest["maximum_sonara_version"]
        notes = path.parent / "NOTES.md"
        if notes.exists():
            item["notes"] = notes.read_text(encoding="utf-8").strip()[:2000]
        releases.append(item)
    if not releases:
        return None
    latest = json.loads((folder / "releases" / releases[0]["version"] / "manifest.json").read_text(encoding="utf-8"))
    return {
        "id": latest["id"],
        "name": latest["name"],
        "description": latest.get("description", ""),
        "author": latest.get("author", ""),
        "license": latest.get("license", ""),
        "official": True,
        "categories": [c for c in latest.get("capabilities", []) if c != "authentication_integration"],
        "repository": REPO,
        "documentation": f"{REPO}/tree/main/{folder.name}",
        "security_review": {"status": "unreviewed"},
        "releases": releases,
    }


def build() -> bytes:
    entries = [e for e in (entry(folder) for folder in modules()) if e is not None]
    index = {"registry_version": 1, "name": "Official Sonara modules", "modules": entries}
    return (json.dumps(index, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the official module directory.")
    parser.add_argument("--release", metavar="MODULE", help="freeze MODULE's current manifest as a release")
    parser.add_argument("--check", action="store_true", help="fail if registry.json is out of date")
    args = parser.parse_args(argv)
    if args.release:
        print(f"wrote {release(ROOT / args.release).relative_to(ROOT)}")
    built = build()
    target = ROOT / "registry.json"
    if args.check:
        if not target.exists() or target.read_bytes() != built:
            print("registry.json is out of date: run python scripts/build_registry.py, then sign it", file=sys.stderr)
            return 1
        print("registry.json is current")
        return 0
    if not target.exists() or target.read_bytes() != built:
        target.write_bytes(built)
        print("wrote registry.json (sign it before committing)")
    else:
        print("registry.json is current")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
