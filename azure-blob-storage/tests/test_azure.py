"""The module end to end through the SDK's harness, against a fake Blob service (httpx.MockTransport, no network)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
from typing import Any

import httpx
import pytest
from sonara_sdk import Manifest
from sonara_sdk.testing import SonaraHarness, StorageHarness

import module.azure as azure
from module.azure import Account, string_to_sign
from module.main import create_module, load_manifest
from tests.fake_azure import KEY, SAS, Blob, FakeAzure

SONG = bytes(range(256)) * 1000  # 256000 bytes


@pytest.fixture
def fake() -> FakeAzure:
    return FakeAzure()


def config(**changes: Any) -> dict[str, Any]:
    return {"account_name": "sonaratest", "container": "music", "account_key": KEY, "sas_token": "",
            "endpoint_suffix": "core.windows.net"} | changes  # fmt: skip


def storage(fake: FakeAzure, **options: Any) -> StorageHarness:
    return SonaraHarness(create_module(fake.transport, **options)).storage("azure_blob")


def test_manifest_is_valid() -> None:
    manifest = load_manifest()
    assert Manifest.from_dict(manifest).check() == []
    assert create_module().storage_manifest() == manifest["storage"]
    provider = manifest["storage"]["providers"][0]
    assert "usage" not in provider["capabilities"] and "server_side_copy" in provider["capabilities"]
    assert [k for k, v in provider["config_schema"].items() if v.get("secret")] == ["account_key", "sas_token"]


def test_shared_key_matches_azure() -> None:
    """Known answers computed with azure-storage-blob 12.31.1's SharedKeyCredentialPolicy for the same requests."""
    account = Account.from_config(config())
    date = {"x-ms-date": "Mon, 30 Nov 2026 08:00:00 GMT", "x-ms-version": "2021-12-02"}
    cases = [
        (httpx.Request("GET", "https://sonaratest.blob.core.windows.net/music?restype=container&comp=list"
                              "&prefix=Albums%2FClara%20Moon&maxresults=5", headers=date),
         "Sgb3LP+Lvk5puOiwEDViD82KYoOqfMYgveBD0y/jk4I="),
        (httpx.Request("PUT", "https://sonaratest.blob.core.windows.net/music/Albums/01%20Paper%20Waltz.flac",
                       headers=date | {"x-ms-blob-type": "BlockBlob", "Content-Type": "application/octet-stream",
                                       "Content-MD5": "XUFAKrxLKna5cZ2REBfFkg=="}, content=b"hello"),
         "AeU1YRSF+CRuuTb3tNajPeEb/K69I643JC8mghqzMRk="),
    ]  # fmt: skip
    assert account.key is not None
    for request, expected in cases:
        digest = hmac.new(account.key, string_to_sign("sonaratest", request).encode(), hashlib.sha256).digest()
        assert base64.b64encode(digest).decode() == expected


def test_settings_are_checked(fake: FakeAzure) -> None:
    disk = storage(fake)
    for changes, words in (({"account_name": "Bad_Name"}, "account name"), ({"container": "-x"}, "container name"),
                           ({"account_key": "not base64!"}, "base64"), ({"account_key": ""}, "account key or a SAS"),
                           ({"account_key": "", "sas_token": "https://x?sv=1"}, "sv=…&sig=…"),
                           ({"endpoint_suffix": "evil/x"}, "endpoint suffix")):  # fmt: skip
        status, answer = disk.head(config(**changes), "a.flac")
        assert (status, answer["error"]) == (400, "invalid_request") and words in answer["message"], answer
    assert not fake.requests  # nothing was sent


def test_connection_test(fake: FakeAzure) -> None:
    disk = storage(fake)
    status, report = disk.test(config(), "Music/")
    assert status == 200 and report == {"ok": True, "detail": "Connected to music in sonaratest with the account key.",
                                        "capabilities": {"list": True}}  # fmt: skip
    report = disk.test(config(account_key="", sas_token="?" + SAS))[1]
    assert report["ok"] is True and report["detail"].endswith("with a SAS token.")
    wrong = base64.b64encode(b"x" * 32).decode()
    report = disk.test(config(account_key=wrong))[1]
    assert report["ok"] is False and "refused the account key or SAS token" in report["detail"]
    report = disk.test(config(container="other"))[1]
    assert report == {"ok": False, "detail": "The container other doesn't exist in sonaratest.", "capabilities": {}}


def test_upload_read_head_copy_delete(fake: FakeAzure) -> None:
    disk, cfg = storage(fake), config()
    key = "Music/Clara Moon/Lanterns/01 Paper Waltz.flac"
    status, written = disk.write(cfg, key, SONG)
    assert status == 200, written
    assert (written["key"], written["size"], written["storage_class"]) == (key, len(SONG), "Hot")
    assert fake.blobs[key].data == SONG
    put = next(r for r in fake.requests if r.method == "PUT")
    assert put.headers["content-md5"] and "%20" in put.url.raw_path.decode()
    status, headers, data = disk.read(cfg, key, 1000, 1999)
    assert (status, data, headers["Content-Range"]) == (206, SONG[1000:2000], f"bytes 1000-1999/{len(SONG)}")
    assert disk.read(cfg, key)[2] == SONG
    assert disk.head(cfg, "Music/none.flac")[1]["error"] == "not_found"
    status, copied = disk.copy(cfg, key, "Backup/01 Paper Waltz.flac")
    assert status == 200 and copied["size"] == len(SONG) and fake.blobs["Backup/01 Paper Waltz.flac"].data == SONG
    assert disk.copy(cfg, "Music/none.flac", "x.flac")[1]["error"] == "not_found"
    assert disk.delete(cfg, "Backup/01 Paper Waltz.flac") == (200, {})
    assert disk.delete(cfg, "Backup/01 Paper Waltz.flac") == (200, {})  # already gone is fine
    assert disk.usage(cfg)[1]["error"] == "not_supported"


def test_large_uploads_use_blocks(fake: FakeAzure, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(azure, "SINGLE_PUT_MAX", 100_000)
    monkeypatch.setattr(azure, "BLOCK_SIZE", 64 * 1024)
    disk, cfg = storage(fake), config()
    status, written = disk.write(cfg, "big.flac", SONG)
    assert status == 200 and written["size"] == len(SONG) and fake.blobs["big.flac"].data == SONG
    blocks = [r for r in fake.requests if b"comp=block&" in r.url.query]
    assert len(blocks) == 4 and any(b"comp=blocklist" in r.url.query for r in fake.requests)


def test_sas_tokens_go_in_the_address(fake: FakeAzure) -> None:
    disk, cfg = storage(fake), config(account_key="", sas_token=SAS)
    assert disk.write(cfg, "a b.flac", b"abc")[0] == 200
    assert disk.copy(cfg, "a b.flac", "c.flac")[0] == 200
    copy = next(r for r in fake.requests if "x-ms-copy-source" in r.headers)
    assert copy.headers["x-ms-copy-source"].endswith("?" + SAS)  # the source is authorized with the token too
    assert all("authorization" not in r.headers for r in fake.requests)


def test_list_paging(fake: FakeAzure) -> None:
    for n in range(25):
        fake.blobs[f"Music/{n:02d}.flac"] = Blob(bytes([n]))
    fake.blobs["Other/z.flac"] = Blob(b"z")
    fake.blobs["Music/folder/"] = Blob(b"")  # a folder marker is no object
    disk, cfg = storage(fake), config()
    first = disk.list(cfg, "Music/", limit=10)[1]
    assert len(first["objects"]) == 10 and first["cursor"] == "Music/10.flac"
    keys = [o["key"] for o in disk.list_all(cfg, "Music/", limit=7)]
    assert keys == [f"Music/{n:02d}.flac" for n in range(25)]
    assert len(disk.list_all(cfg)) == 26
    assert disk.list(config(container="other"))[1]["error"] == "unavailable"  # a missing container is an outage


def test_archive_tier(fake: FakeAzure) -> None:
    fake.blobs["old.flac"] = Blob(SONG, tier="Archive")
    disk, cfg = storage(fake), config()
    head = disk.head(cfg, "old.flac")[1]
    assert head["archived"] is True and head["storage_class"] == "Archive"
    assert disk.list(cfg)[1]["objects"][0]["archived"] is True
    status, _, data = disk.read(cfg, "old.flac", 0, 99)
    assert status == 409 and b"archived" in data


def test_copies_that_take_time(fake: FakeAzure) -> None:
    fake.blobs["a.flac"] = Blob(SONG)
    fake.pending_polls = 2
    assert storage(fake).copy(config(), "a.flac", "b.flac")[0] == 200
    fake.pending_polls = 1000
    slow = storage(fake, copy_wait_s=0.3)
    status, answer = slow.copy(config(), "a.flac", "c.flac")
    assert (status, answer["error"]) == (503, "unavailable") and "still copying" in answer["message"]
    fake.pending_polls = 1  # a retry waits for the copy already running instead of starting another
    before = sum(1 for r in fake.requests if "x-ms-copy-source" in r.headers)
    assert slow.copy(config(), "a.flac", "c.flac")[0] == 200
    assert sum(1 for r in fake.requests if "x-ms-copy-source" in r.headers) == before


def test_snapshots_are_never_deleted(fake: FakeAzure) -> None:
    fake.blobs["kept.flac"] = Blob(b"x", snapshots=True)
    status, answer = storage(fake).delete(config(), "kept.flac")
    assert (status, answer["error"]) == (412, "precondition_failed") and "kept.flac" in fake.blobs


def test_credentials_never_appear_in_answers_or_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"can't connect to {request.url}", request=request)

    disk = SonaraHarness(create_module(httpx.MockTransport(refuse))).storage("azure_blob")
    answers = [disk.head(config(account_key="", sas_token=SAS), "a.flac"), disk.test(config(account_key="", sas_token=SAS)),
               disk.head(config(), "a.flac")]  # fmt: skip
    assert answers[0][1]["error"] == "unavailable" and answers[1][1]["ok"] is False
    text = repr(answers) + caplog.text
    assert "c2lnbmF0dXJl" not in text and "sig=" not in text and KEY not in text


def test_health(fake: FakeAzure) -> None:
    harness = SonaraHarness(create_module(fake.transport))
    harness.storage("azure_blob").head(config(), "nothing.flac")
    health = harness.health()
    assert (health["status"], health["calls"], health["failures"]) == ("ok", 1, 1)
    assert health["last_failure"]["code"] == "not_found"
