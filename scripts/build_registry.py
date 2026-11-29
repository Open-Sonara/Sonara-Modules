"""Build the official module directory (registry.json) from the release manifests in this repository.

    python scripts/build_registry.py --release listening-journal   # freeze the module's current manifest as a release
    python scripts/build_registry.py                               # rebuild registry.json from every release
    python scripts/build_registry.py --check                       # fail if registry.json is out of date
    python scripts/build_registry.py --key ~/.sonara-keys/official-modules.pem   # also sign (needs cryptography)
    python scripts/build_registry.py --key … --export ../Sonara-Registry/official   # signed entries for the registry

A release is ``<module>/releases/<version>/manifest.json``: the module's ``manifest.json`` with its
``frontend/extension.json`` merged in, exactly as Sonara receives it. A module with an ``assets/`` folder (the files of
its custom components) gets them copied to ``releases/<version>/assets/`` and listed in the manifest's ``assets``
with their SHA-256 checksums and that folder's address as ``base_url``. Releases are never changed after they're
published (the directory lists their SHA-256 checksums), so ``--release`` refuses to overwrite one.

With ``--key``, new releases get a ``manifest_signature`` and the index is signed into ``registry.json.sig``
(Ed25519). Without it, existing release signatures are kept. ``--check`` also verifies registry.json.sig against
``registry.pub``, the published public key. Sonara refuses an index whose signature doesn't match when
``SONARA_OFFICIAL_MODULES_PUBLIC_KEY`` is set.

``--export DIR`` writes each module's entry for the Sonara registry (registry_version 2) to
``DIR/modules/<id>.json``, with an ``official_signature`` over the entry's canonical JSON (kept while the entry is
unchanged, so a key is only needed when something changed). Sonara-Registry builds its index from those files.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
REPO = "https://github.com/Open-Sonara/Sonara-Modules"
RAW = "https://raw.githubusercontent.com/Open-Sonara/Sonara-Modules/main"


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split("-")[0].split("+")[0].split("."))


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
    source = folder / "assets"
    if source.is_dir():
        files = []
        for path in sorted(p for p in source.rglob("*") if p.is_file()):
            relative = path.relative_to(source).as_posix()
            copy = target.parent / "assets" / relative
            copy.parent.mkdir(parents=True, exist_ok=True)
            data = path.read_bytes()
            copy.write_bytes(data)
            files.append({"path": relative, "sha256": hashlib.sha256(data).hexdigest()})
        base = f"{RAW}/{(target.parent / 'assets').relative_to(ROOT).as_posix()}/"
        manifest["assets"] = {"base_url": base, "files": files}
    target.write_bytes((json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return target


def existing_signatures() -> dict[tuple[str, str], str]:
    """Release signatures already published, by (manifest_url, sha256), so rebuilding doesn't need the key."""
    path = ROOT / "registry.json"
    if not path.exists():
        return {}
    out = {}
    for module in json.loads(path.read_text(encoding="utf-8")).get("modules", []):
        for item in module.get("releases", []):
            if item.get("manifest_signature"):
                out[(item["manifest_url"], item["manifest_sha256"])] = item["manifest_signature"]
    return out


def signer(key_path: Path | None) -> Any:
    if key_path is None:
        return None
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = serialization.load_pem_private_key(key_path.expanduser().read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise SystemExit("not an Ed25519 private key")
    return key


def entry(folder: Path, signatures: dict[tuple[str, str], str], key: Any = None) -> dict[str, Any] | None:
    releases = []
    for path in sorted(
        (folder / "releases").glob("*/manifest.json"), key=lambda p: version_key(p.parent.name), reverse=True
    ):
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
            "runtime": manifest.get("runtime", "container"),
        }
        if manifest.get("maximum_sonara_version"):
            item["maximum_sonara_version"] = manifest["maximum_sonara_version"]
        signature = signatures.get((item["manifest_url"], item["manifest_sha256"]))
        if signature is None and key is not None:
            signature = base64.b64encode(key.sign(raw)).decode()
        if signature:
            item["manifest_signature"] = signature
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


def build(key: Any = None) -> bytes:
    signatures = existing_signatures()
    entries = [e for e in (entry(folder, signatures, key) for folder in modules()) if e is not None]
    index = {"registry_version": 1, "name": "Official Sonara modules", "modules": entries}
    return (json.dumps(index, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def canonical(entry: dict[str, Any]) -> bytes:
    """What an ``official_signature`` covers (the same as Sonara's)."""
    body = {k: v for k, v in entry.items() if k not in ("official", "official_signature")}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def export(directory: Path, key: Any) -> list[Path]:
    """Signed registry entries (type module) for Sonara-Registry's official/modules/."""
    written = []
    signatures = existing_signatures()
    target_dir = directory / "modules"
    target_dir.mkdir(parents=True, exist_ok=True)
    for folder in modules():
        item = entry(folder, signatures, key)
        if item is None:
            continue
        item.pop("official", None)
        item = {"type": "module", **item}
        target = target_dir / f"{item['id']}.json"
        old = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
        if old and canonical(old) == canonical(item) and old.get("official_signature"):
            item["official_signature"] = old["official_signature"]
        elif key is not None:
            item["official_signature"] = base64.b64encode(key.sign(canonical(item))).decode()
        else:
            raise SystemExit(f"{item['id']} changed: run again with --key to sign its registry entry")
        data = (json.dumps(item, indent=2, ensure_ascii=False) + chr(10)).encode("utf-8")
        if not target.exists() or target.read_bytes() != data:
            target.write_bytes(data)
            written.append(target)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the official module directory.")
    parser.add_argument("--release", metavar="MODULE", help="freeze MODULE's current manifest as a release")
    parser.add_argument("--check", action="store_true", help="fail if registry.json is out of date or badly signed")
    parser.add_argument("--key", type=Path, help="Ed25519 private key (PEM): sign new releases and the index")
    parser.add_argument("--export", type=Path, metavar="DIR", help="write signed Sonara registry entries to DIR/modules")
    args = parser.parse_args(argv)
    if args.release:
        print(f"wrote {release(ROOT / args.release).relative_to(ROOT)}")
    key = signer(args.key)
    built = build(key)
    target, sig = ROOT / "registry.json", ROOT / "registry.json.sig"
    if args.check:
        if not target.exists() or target.read_bytes() != built:
            print("registry.json is out of date: run python scripts/build_registry.py --key …", file=sys.stderr)
            return 1
        problem = verify_index()
        if problem:
            print(problem, file=sys.stderr)
            return 1
        print("registry.json is current and signed")
        return 0
    if not target.exists() or target.read_bytes() != built:
        target.write_bytes(built)
        print("wrote registry.json")
    if key is not None:
        sig.write_text(base64.b64encode(key.sign(built)).decode() + chr(10), encoding="ascii")
        print("wrote registry.json.sig")
    if args.export:
        for path in export(args.export, key):
            print(f"wrote {path}")
    elif not sig.exists() or verify_index():
        print("registry.json isn't signed yet: run again with --key", file=sys.stderr)
    return 0


def verify_index() -> str | None:
    """None when registry.json.sig matches registry.json and registry.pub (or when there's no key yet)."""
    pub, sig = ROOT / "registry.pub", ROOT / "registry.json.sig"
    if not pub.exists():
        return None
    if not sig.exists():
        return "registry.json.sig is missing"
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        return "checking the signature needs the cryptography package"
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(pub.read_text(encoding="ascii").strip()))
    try:
        key.verify(base64.b64decode(sig.read_text(encoding="ascii").strip()), (ROOT / "registry.json").read_bytes())
    except (InvalidSignature, ValueError):
        return "registry.json.sig doesn't match registry.json and registry.pub"
    return None


if __name__ == "__main__":
    raise SystemExit(main())
