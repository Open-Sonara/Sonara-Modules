"""The module end to end through the SDK's harness, against an in-process WebDAV server (127.0.0.1 only)."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

import pytest
from sonara_sdk import Manifest
from sonara_sdk.testing import SonaraHarness, StorageHarness

from module.main import create_module, load_manifest
from tests.fake_dav import FakeDav

SONG = bytes(range(256)) * 1000  # 256000 bytes


@pytest.fixture
def dav() -> Iterator[FakeDav]:
    with FakeDav() as server:
        yield server


def config(dav: FakeDav, **changes: Any) -> dict[str, Any]:
    return {"base_url": dav.url, "username": dav.username, "password": dav.password} | changes


def storage() -> StorageHarness:
    return SonaraHarness(create_module()).storage("webdav")


def test_manifest_is_valid() -> None:
    manifest = load_manifest()
    assert Manifest.from_dict(manifest).check() == []
    assert manifest["permissions"] == ["storage:adapter"] and manifest["capabilities"] == ["storage_integration"]
    assert create_module().storage_manifest() == manifest["storage"]
    schema = manifest["storage"]["providers"][0]["config_schema"]
    assert [k for k, v in schema.items() if v.get("secret")] == ["password"]


def test_connection_test(dav: FakeDav) -> None:
    disk = storage()
    status, report = disk.test(config(dav), "Music/")
    assert status == 200 and report["ok"] is True, report
    assert report["detail"] == "Connected to 127.0.0.1 as zoey." and report["capabilities"] == {
        "list": True,
        "usage": True,
    }
    status, report = disk.test(config(dav, password="wrong"))
    assert report["ok"] is False and "refused the user name or password" in report["detail"]
    dav.root_missing = True
    assert "doesn't exist" in disk.test(config(dav))[1]["detail"]


def test_addresses_are_checked(dav: FakeDav) -> None:
    disk = storage()
    # http is only for your own network: a public address is refused before anything is sent
    status, answer = disk.head(config(dav, base_url="http://93.184.216.34/dav/"), "a.flac")
    assert (status, answer["error"]) == (400, "invalid_request") and "own network" in answer["message"]
    assert disk.head(config(dav, base_url="ftp://127.0.0.1/"), "a")[1]["error"] == "invalid_request"
    answer = disk.head(config(dav, base_url=dav.url.replace("http://", "http://zoey:x@")), "a")[1]
    assert "their own fields" in answer["message"]
    assert disk.head(config(dav, base_url=dav.url.rstrip("/")), "missing.flac")[1]["error"] == "not_found"


def test_upload_read_head_copy_delete(dav: FakeDav) -> None:
    disk, cfg = storage(), config(dav)
    status, written = disk.write(cfg, "Music/Clara Moon/Lanterns/01 Paper Waltz.flac", SONG)
    assert status == 200, written
    assert (written["key"], written["size"]) == ("Music/Clara Moon/Lanterns/01 Paper Waltz.flac", len(SONG))
    assert written["etag"] and written["last_modified"].endswith("Z")
    assert {"Music/", "Music/Clara Moon/", "Music/Clara Moon/Lanterns/"} <= dav.folders  # MKCOL created them
    put = next(h for m, _, h in dav.requests if m == "PUT")
    assert put["OC-Checksum"].startswith("SHA256:") and put["Content-Length"] == str(len(SONG))
    key = "Music/Clara Moon/Lanterns/01 Paper Waltz.flac"
    status, headers, data = disk.read(cfg, key, 1000, 1999)
    assert (status, data, headers["Content-Range"]) == (206, SONG[1000:2000], f"bytes 1000-1999/{len(SONG)}")
    assert disk.read(cfg, key)[2] == SONG
    assert disk.head(cfg, key)[1]["size"] == len(SONG)
    assert disk.head(cfg, "Music/Clara Moon")[1]["error"] == "not_found"  # a folder isn't an object
    status, copied = disk.copy(cfg, key, "Backup/2026/01 Paper Waltz.flac")
    assert status == 200 and copied["size"] == len(SONG) and dav.files["Backup/2026/01 Paper Waltz.flac"][0] == SONG
    assert disk.copy(cfg, "Music/none.flac", "x.flac")[1]["error"] == "not_found"
    assert disk.delete(cfg, "Backup/2026/01 Paper Waltz.flac") == (200, {})
    assert disk.delete(cfg, "Backup/2026/01 Paper Waltz.flac") == (200, {})  # already gone is fine
    assert disk.write(cfg, key, SONG, sha256="0" * 64)[1]["error"] == "checksum_mismatch"


def test_servers_that_ignore_range(dav: FakeDav) -> None:
    dav.put("a.flac", SONG)
    dav.ignore_range = True
    status, _, data = storage().read(config(dav), "a.flac", 5000, 5099)
    assert (status, data) == (206, SONG[5000:5100])


def test_list_walks_folders_in_key_order(dav: FakeDav) -> None:
    names = ["Music/A/1.flac", "Music/A/2.flac", "Music/A-B/x.flac", "Music/A b/y.flac", "Music/B/Disc 1/1.flac",
             "Music/B/Disc 1/2.flac", "Music/B/Disc 2/1.flac", "Music/cover.jpg", "Music/Ä/ü.flac", "Other/z.flac"]  # fmt: skip
    for name in names:
        dav.put(name, name.encode())
    disk, cfg = storage(), config(dav)
    expected = sorted(n for n in names if n.startswith("Music/"))
    for limit in (1, 2, 3, 1000):
        assert [o["key"] for o in disk.list_all(cfg, "Music/", limit=limit)] == expected
    assert [o["key"] for o in disk.list_all(cfg, "Music/B/Disc", limit=2)] == [
        n for n in expected if n.startswith("Music/B/Disc")
    ]
    assert [o["key"] for o in disk.list_all(cfg)] == sorted(names)
    first = disk.list(cfg, "Music/", limit=3)[1]
    assert len(first["objects"]) == 3 and first["cursor"]
    assert disk.list(cfg, "Music/", cursor="%%%")[1]["error"] == "invalid_request"
    assert disk.list(cfg, "Nothing/")[1] == {"objects": [], "cursor": None}  # a missing folder holds nothing
    dav.root_missing = True  # but a missing root is an outage, never an empty library
    assert disk.list(cfg, "Music/")[1]["error"] == "unavailable"


def test_usage(dav: FakeDav) -> None:
    assert storage().usage(config(dav)) == (200, {"used_bytes": 123456, "object_count": None})
    dav.quota = None
    assert storage().usage(config(dav))[1]["error"] == "not_supported"


def test_credentials_never_appear_in_answers_or_logs(dav: FakeDav, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    disk = storage()
    answers = [disk.head(config(dav, password="Very$ecret-Pass"), "a.flac"),
               disk.list(config(dav, base_url="http://127.0.0.1:1/dav/", password="Very$ecret-Pass")),
               disk.test(config(dav, password="Very$ecret-Pass"))]  # fmt: skip
    assert answers[0][1]["error"] == "access_denied" and answers[1][1]["error"] == "unavailable"
    text = repr(answers) + caplog.text
    assert "Very$ecret-Pass" not in text and "Very%24ecret" not in text


def test_health(dav: FakeDav) -> None:
    module = create_module()
    harness = SonaraHarness(module)
    harness.storage("webdav").head(config(dav), "nothing.flac")
    health = harness.health()
    assert health["status"] == "ok" and health["calls"] == 1 and health["failures"] == 1
    assert health["last_failure"]["code"] == "not_found"
