"""The module end to end through the SDK's harness, against an in-process SFTP server (127.0.0.1 only)."""

from __future__ import annotations

import io
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import paramiko
import pytest
from sonara_sdk import Manifest
from sonara_sdk.testing import SonaraHarness, StorageHarness

from module.main import create_module, load_manifest
from tests.fake_sftp import FakeSftp

SONG = bytes(range(256)) * 50_000  # 12.8 MB: more than one read window


@pytest.fixture(scope="module")
def host_keys() -> list[paramiko.PKey]:
    return [paramiko.RSAKey.generate(2048), paramiko.ECDSAKey.generate()]


@pytest.fixture
def server(tmp_path: Path, host_keys: list[paramiko.PKey]) -> Iterator[FakeSftp]:
    with FakeSftp(tmp_path, host_keys=host_keys[:1]) as fake:
        yield fake


def config(server: FakeSftp, **changes: Any) -> dict[str, Any]:
    return {"host": "127.0.0.1", "port": server.port, "username": server.username, "password": server.password,
            "host_key_fingerprint": server.fingerprint(), "base_path": ""} | changes  # fmt: skip


def storage() -> StorageHarness:
    return SonaraHarness(create_module()).storage("sftp")


def test_manifest_is_valid() -> None:
    manifest = load_manifest()
    assert Manifest.from_dict(manifest).check() == []
    assert create_module().storage_manifest() == manifest["storage"]
    provider = manifest["storage"]["providers"][0]
    assert "server_side_copy" not in provider["capabilities"]  # SFTP has none: copies run inside the module
    secret = [k for k, v in provider["config_schema"].items() if v.get("secret")]
    assert secret == ["password", "private_key", "private_key_passphrase"]


def test_connection_test_and_host_keys(server: FakeSftp) -> None:
    disk = storage()
    status, report = disk.test(config(server))
    assert status == 200 and report["ok"] is True, report
    assert report["detail"] == "Connected to 127.0.0.1 as zoey; the host key matches."
    # a different key is refused before any credential is sent
    other = paramiko.RSAKey.generate(1024).fingerprint
    before = len(server.auths)
    report = disk.test(config(server, host_key_fingerprint=other))[1]
    assert report["ok"] is False and server.fingerprint() in report["detail"] and "doesn't match" in report["detail"]
    assert len(server.auths) == before
    assert disk.test(config(server, host_key_fingerprint="MD5:aa:bb"))[1]["detail"].startswith(
        "The host key fingerprint must be"
    )
    assert disk.test(config(server, host_key_fingerprint=""))[1]["ok"] is False
    report = disk.test(config(server, password="wrong"))[1]
    assert report["ok"] is False and "refused the user name, password or key" in report["detail"]
    assert disk.test(config(server, base_path="/nowhere"))[1]["detail"].startswith("The folder doesn't exist")


def test_the_matching_host_key_type_is_found(tmp_path: Path, host_keys: list[paramiko.PKey]) -> None:
    with FakeSftp(tmp_path, host_keys=host_keys) as fake:
        # paramiko prefers the ECDSA key; with only the RSA key's fingerprint the module tries each key type in turn
        only_rsa = config(fake, host_key_fingerprint=fake.fingerprint(0))
        assert storage().test(only_rsa)[1]["ok"] is True
        assert storage().test(config(fake, host_key_fingerprint=fake.fingerprint(1)))[1]["ok"] is True
        both = config(fake, host_key_fingerprint=f"{fake.fingerprint(0)}, {fake.fingerprint(1)}")
        assert storage().test(both)[1]["ok"] is True


def test_private_keys(server: FakeSftp) -> None:
    client = paramiko.ECDSAKey.generate()
    server.client_key = client
    text = io.StringIO()
    client.write_private_key(text, password="phrase")
    cfg = config(server, password="", private_key=text.getvalue(), private_key_passphrase="phrase")
    assert storage().test(cfg)[1]["ok"] is True
    assert ("publickey", "zoey") in server.auths
    assert "passphrase" in storage().test(cfg | {"private_key_passphrase": ""})[1]["detail"]
    assert "can't be read" in storage().test(cfg | {"private_key": "not a key"})[1]["detail"]
    assert storage().test(config(server, password=""))[1]["detail"] == "Enter a password or a private key."


def test_upload_read_head_copy_delete(server: FakeSftp) -> None:
    disk, cfg = storage(), config(server)
    key = "Music/Clara Moon/Lanterns/01 Paper Waltz.flac"
    status, written = disk.write(cfg, key, SONG)
    assert status == 200, written
    assert (written["key"], written["size"]) == (key, len(SONG)) and written["etag"]
    assert (server.root / key).read_bytes() == SONG
    assert not [p for p in server.root.rglob("*.part")]  # the temporary name is gone
    status, headers, data = disk.read(cfg, key, 9_000_000, 9_999_999)
    assert (status, data, headers["Content-Range"]) == (
        206,
        SONG[9_000_000:10_000_000],
        f"bytes 9000000-9999999/{len(SONG)}",
    )
    assert disk.read(cfg, key)[2] == SONG
    assert disk.read(cfg, "Music/none.flac")[0] == 404
    assert disk.head(cfg, "Music/Clara Moon")[1]["error"] == "not_found"  # a folder isn't an object
    status, copied = disk.copy(cfg, key, "Backup/2026/01 Paper Waltz.flac")
    assert status == 200 and copied["size"] == len(SONG)
    assert (server.root / "Backup/2026/01 Paper Waltz.flac").read_bytes() == SONG
    status, _ = disk.write(cfg, key, b"replaced")  # writing over a file replaces it
    assert status == 200 and (server.root / key).read_bytes() == b"replaced"
    assert disk.delete(cfg, "Backup/2026/01 Paper Waltz.flac") == (200, {})
    assert disk.delete(cfg, "Backup/2026/01 Paper Waltz.flac") == (200, {})  # already gone is fine
    assert disk.write(cfg, key, SONG, sha256="0" * 64)[1]["error"] == "checksum_mismatch"
    assert (server.root / key).read_bytes() == b"replaced"
    assert disk.usage(cfg)[1]["error"] == "not_supported"


def test_servers_without_posix_rename(tmp_path: Path, host_keys: list[paramiko.PKey]) -> None:
    with FakeSftp(tmp_path, host_keys=host_keys[:1], posix_rename=False) as fake:
        disk, cfg = storage(), config(fake)
        assert disk.write(cfg, "a.flac", b"one")[0] == 200
        assert disk.write(cfg, "a.flac", b"two")[0] == 200
        assert (tmp_path / "a.flac").read_bytes() == b"two"
        assert sorted(p.name for p in tmp_path.iterdir()) == ["a.flac"]


def test_list_walks_folders_in_key_order(server: FakeSftp) -> None:
    names = ["Music/A/1.flac", "Music/A/2.flac", "Music/A-B/x.flac", "Music/A b/y.flac", "Music/B/Disc 1/1.flac",
             "Music/B/Disc 1/2.flac", "Music/B/Disc 2/1.flac", "Music/cover.jpg", "Music/Ä/ü.flac", "Other/z.flac"]  # fmt: skip
    for name in names:
        (server.root / name).parent.mkdir(parents=True, exist_ok=True)
        (server.root / name).write_bytes(name.encode())
    disk, cfg = storage(), config(server)
    expected = sorted(n for n in names if n.startswith("Music/"))
    for limit in (1, 3, 1000):
        assert [o["key"] for o in disk.list_all(cfg, "Music/", limit=limit)] == expected
    assert [o["key"] for o in disk.list_all(cfg, "Music/B/Disc", limit=2)] == [n for n in expected if "/B/Disc" in n]
    assert [o["key"] for o in disk.list_all(cfg)] == sorted(names)
    assert disk.list(cfg, "Nothing/")[1] == {"objects": [], "cursor": None}
    assert disk.list(cfg, "", cursor="!!")[1]["error"] == "invalid_request"
    # the base folder: a sub-folder as the root, and a missing one is an outage, not an empty library
    in_music = [o["key"] for o in disk.list_all(config(server, base_path="/Music"))]
    assert in_music == [n.removeprefix("Music/") for n in expected]
    assert disk.list(config(server, base_path="/gone"))[1]["error"] == "unavailable"


def test_connections_are_reused(server: FakeSftp) -> None:
    disk, cfg = storage(), config(server)
    disk.write(cfg, "a.flac", b"abc")
    before = server.connections
    for _ in range(5):
        assert disk.head(cfg, "a.flac")[0] == 200
        assert disk.read(cfg, "a.flac", 0, 1)[2] == b"ab"
    assert server.connections == before


def test_credentials_never_appear_in_answers_or_logs(server: FakeSftp, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    disk = storage()
    answers = [disk.head(config(server, password="Very$ecret-Pass"), "a.flac"),
               disk.list(config(server, port=1, password="Very$ecret-Pass")),
               disk.test(config(server, password="Very$ecret-Pass"))]  # fmt: skip
    assert answers[0][1]["error"] == "access_denied" and answers[1][1]["error"] == "unavailable"
    assert "Very$ecret-Pass" not in repr(answers) + caplog.text


def test_health(server: FakeSftp) -> None:
    harness = SonaraHarness(create_module())
    harness.storage("sftp").head(config(server), "nothing.flac")
    health = harness.health()
    assert (health["status"], health["calls"], health["failures"]) == ("ok", 1, 1)
    assert health["last_failure"]["code"] == "not_found"
