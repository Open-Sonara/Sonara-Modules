"""The Azure Blob Storage provider: Sonara's storage calls as Blob service REST requests (httpx), signed with the
account key (Shared Key) or authorized with a SAS token.

* list: List Blobs with ``prefix``, ``maxresults`` and Azure's own ``marker`` as the cursor.
* head: Get Blob Properties (``HEAD``). read: Get Blob with ``x-ms-range``.
* write: Put Blob up to 64 MiB, above that Put Block (16 MiB blocks, more when needed to stay under 50,000) and Put
  Block List; every request carries ``Content-MD5``, which Azure checks.
* copy: Copy Blob on the server, polling until it completes. delete: Delete Blob.

The account key and SAS token never appear in logs or errors: the key only signs, and URLs carrying the SAS token
are never part of a message.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import format_datetime, parsedate_to_datetime
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import httpx
from defusedxml.ElementTree import fromstring
from sonara_sdk.storage import (
    AccessDenied,
    InvalidRequest,
    ListPage,
    ObjectArchived,
    ObjectNotFound,
    PreconditionFailed,
    ProviderUnavailable,
    QuotaExceeded,
    StorageError,
    StorageObject,
    TestResult,
    UploadStream,
)

API_VERSION = "2021-12-02"
CHUNK = 1024 * 1024
SINGLE_PUT_MAX = 64 * 1024 * 1024
BLOCK_SIZE = 16 * 1024 * 1024
MAX_BLOCKS = 50_000
COPY_WAIT_S = 25.0
ACCOUNT = re.compile(r"^[a-z0-9]{3,24}$")
CONTAINER = re.compile(r"^(?!.*--)[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
SUFFIX = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
# the standard headers Shared Key signs, in order (Range stays empty: reads use x-ms-range)
SIGNED_HEADERS = ("content-encoding", "content-language", "content-length", "content-md5", "content-type", "date",
                  "if-modified-since", "if-match", "if-none-match", "if-unmodified-since", "range")  # fmt: skip


@dataclass(frozen=True)
class Account:
    name: str
    container: str
    key: bytes | None
    sas: str | None
    suffix: str

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> Account:
        name = str(config.get("account_name") or "").strip()
        container = str(config.get("container") or "").strip()
        suffix = str(config.get("endpoint_suffix") or "core.windows.net").strip().lower()
        if not ACCOUNT.fullmatch(name):
            raise InvalidRequest("The storage account name is 3 to 24 lower-case letters and digits.")
        if not CONTAINER.fullmatch(container):
            raise InvalidRequest("The container name is 3 to 63 lower-case letters, digits and single hyphens.")
        if not SUFFIX.fullmatch(suffix):
            raise InvalidRequest("The endpoint suffix is a domain such as core.windows.net.")
        key_text = str(config.get("account_key") or "").strip()
        sas = str(config.get("sas_token") or "").strip().lstrip("?") or None
        key = None
        if key_text:
            try:
                key = base64.b64decode(key_text, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise InvalidRequest("The account key isn't valid base64. Copy it again from Access keys.") from exc
        if key is None and sas is None:
            raise InvalidRequest("Enter the account key or a SAS token.")
        if sas is not None and ("sig=" not in sas or any(c in sas for c in " \n\r")):
            raise InvalidRequest("The SAS token should look like sv=…&sig=…, without the address in front.")
        return cls(name, container, key, sas, suffix)

    @property
    def endpoint(self) -> str:
        return f"https://{self.name}.blob.{self.suffix}"

    def url(self, key: str | None = None) -> str:
        path = f"/{self.container}" + (f"/{quote(key, safe='/')}" if key else "")
        return self.endpoint + path

    @property
    def cache_key(self) -> str:
        parts = (self.name, self.container, self.suffix, (self.key or b"").hex(), self.sas or "")
        return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def string_to_sign(account: str, request: httpx.Request) -> str:
    """Shared Key's string to sign for the Blob service (version 2009-09-19 and later)."""
    headers = {k.lower(): v for k, v in request.headers.items()}
    values = []
    for name in SIGNED_HEADERS:
        value = headers.get(name, "")
        if name == "content-length" and value == "0":
            value = ""  # an empty body is signed as an empty string
        values.append(value)
    canonical_headers = "".join(
        f"{name}:{headers[name].strip()}\n" for name in sorted(h for h in headers if h.startswith("x-ms-"))
    )
    raw_path = request.url.raw_path.split(b"?", 1)[0].decode("ascii")
    resource = f"/{account}{raw_path}"
    params: dict[str, list[str]] = {}
    for pair in request.url.query.decode("ascii").split("&") if request.url.query else []:
        name, _, value = pair.partition("=")
        params.setdefault(unquote(name).lower(), []).append(unquote(value))
    for name in sorted(params):
        resource += f"\n{name}:{','.join(sorted(params[name]))}"
    return request.method.upper() + "\n" + "\n".join(values) + "\n" + canonical_headers + resource


def sign(account: Account, request: httpx.Request) -> None:
    """Add the date, version and authorization to ``request``."""
    request.headers["x-ms-date"] = format_datetime(datetime.now(UTC), usegmt=True)
    request.headers["x-ms-version"] = API_VERSION
    if account.key is None:
        return  # authorized by the SAS token in the address
    digest = hmac.new(account.key, string_to_sign(account.name, request).encode("utf-8"), hashlib.sha256).digest()
    request.headers["Authorization"] = f"SharedKey {account.name}:{base64.b64encode(digest).decode()}"


def _time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _etag(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    return value[1:-1] if len(value) >= 2 and value[0] == value[-1] == '"' else value


class Body:
    """The bytes of a Get Blob, as chunks; ``close()`` releases the connection even when nothing was read."""

    def __init__(self, response: httpx.Response, length: int) -> None:
        self.response, self.length = response, length

    def __iter__(self) -> Iterator[bytes]:
        left = self.length
        try:
            for chunk in self.response.iter_raw(CHUNK):
                chunk = chunk[:left]
                left -= len(chunk)
                if chunk:
                    yield chunk
                if left <= 0:
                    return
        except httpx.TransportError as exc:
            raise ProviderUnavailable("Azure stopped sending the blob.") from exc
        finally:
            self.close()

    def close(self) -> None:
        self.response.close()


class AzureBlobStorage:
    """Sonara storage calls on an Azure Blob Storage container. ``transport`` replaces the network (tests)."""

    def __init__(self, transport: httpx.BaseTransport | None = None, *, timeout: float = 30.0,
                 copy_wait_s: float = COPY_WAIT_S) -> None:  # fmt: skip
        self.transport, self.timeout, self.copy_wait_s = transport, timeout, copy_wait_s
        self._clients: OrderedDict[str, httpx.Client] = OrderedDict()
        self._lock = threading.Lock()

    # --- requests --------------------------------------------------------------------------------------------
    def _client(self, account: Account) -> httpx.Client:
        with self._lock:
            client = self._clients.get(account.cache_key)
            if client is None:
                client = httpx.Client(transport=self.transport, timeout=httpx.Timeout(self.timeout, connect=10.0),
                                      follow_redirects=False, headers={"User-Agent": "sonara-azure-blob-storage/1.0"})  # fmt: skip
                self._clients[account.cache_key] = client
                while len(self._clients) > 8:
                    self._clients.popitem(last=False)[1].close()
            else:
                self._clients.move_to_end(account.cache_key)
            return client

    def close(self) -> None:
        with self._lock:
            for client in self._clients.values():
                client.close()
            self._clients.clear()

    def _send(self, account: Account, method: str, url: str, *, params: dict[str, str] | None = None,
              headers: dict[str, str] | None = None, content: Any = None, stream: bool = False) -> httpx.Response:  # fmt: skip
        client = self._client(account)
        # the query is encoded here (%20 for spaces, never +), and a SAS token is appended exactly as Azure gave it
        parts = [f"{quote(k, safe='')}={quote(v, safe='')}" for k, v in (params or {}).items()]
        if account.key is None and account.sas:
            parts.append(account.sas)
        request = client.build_request(method, url + ("?" + "&".join(parts) if parts else ""), headers=headers or {},
                                       content=content)  # fmt: skip
        sign(account, request)
        try:
            return client.send(request, stream=stream)
        except httpx.TimeoutException as exc:
            raise ProviderUnavailable(f"{account.name}.blob.{account.suffix} didn't answer in time.") from exc
        except httpx.TransportError as exc:
            raise ProviderUnavailable(f"{account.name}.blob.{account.suffix} can't be reached.") from exc

    @staticmethod
    def _fail(response: httpx.Response, what: str) -> StorageError:
        status, code = response.status_code, response.headers.get("x-ms-error-code", "")
        if status == 403 and code == "AuthorizationPermissionMismatch":
            return AccessDenied("The SAS token doesn't allow this. It needs read, add, create, write, delete and list "
                                "permissions on the container.")  # fmt: skip
        if status in (401, 403):
            return AccessDenied("Azure refused the account key or SAS token (or the token has expired).")
        if status == 404 and code == "ContainerNotFound":
            return ProviderUnavailable("The container doesn't exist in this storage account.")
        if status == 404:
            return ObjectNotFound(f"{what} doesn't exist in the container.")
        if status == 409 and code == "BlobArchived":
            return ObjectArchived(f"{what} is in the Archive tier. Rehydrate it in Azure before Sonara can read it.")
        if status == 409 and code == "SnapshotsPresent":
            return PreconditionFailed(f"{what} has snapshots, which Sonara doesn't delete. Remove them in Azure first.")
        if status == 409 and code == "PendingCopyOperation":
            return ProviderUnavailable(f"A copy to {what} is still running in Azure; try again later.")
        if status in (409, 412):
            return PreconditionFailed(f"Azure refused to change {what} ({code or status}).")
        if status == 413:
            return QuotaExceeded(f"Azure refused {what}: it's too large.")
        return ProviderUnavailable(f"Azure answered {status}{f' ({code})' if code else ''} for {what}.")

    # --- objects ---------------------------------------------------------------------------------------------
    @staticmethod
    def _from_headers(key: str, headers: httpx.Headers) -> StorageObject:
        tier = headers.get("x-ms-access-tier")  # Archive blobs (rehydrating ones too) can't be read
        return StorageObject(key=key, size=int(headers.get("content-length") or 0),
                             last_modified=_time(headers.get("last-modified")), etag=_etag(headers.get("etag")),
                             version=headers.get("x-ms-version-id"), storage_class=tier, archived=tier == "Archive",
                             content_type=headers.get("content-type"))  # fmt: skip

    def test(self, config: dict[str, Any], prefix: str) -> TestResult:
        account = Account.from_config(config)
        try:
            self.list(config, prefix, None, 1)
        except ProviderUnavailable as exc:
            if "container doesn't exist" not in exc.message:
                raise
            return TestResult(False, f"The container {account.container} doesn't exist in {account.name}.")
        how = "the account key" if account.key is not None else "a SAS token"
        return TestResult(True, f"Connected to {account.container} in {account.name} with {how}.", {"list": True})

    def list(self, config: dict[str, Any], prefix: str, cursor: str | None, limit: int) -> ListPage:
        account = Account.from_config(config)
        params = {"restype": "container", "comp": "list", "maxresults": str(limit)}
        if prefix:
            params["prefix"] = prefix
        if cursor:
            params["marker"] = cursor
        response = self._send(account, "GET", account.url(), params=params)
        if response.status_code != 200:
            raise self._fail(response, "The container")
        try:
            root = fromstring(response.content)
        except Exception as exc:
            raise ProviderUnavailable("Azure sent a listing Sonara can't read.") from exc
        objects: list[StorageObject | dict[str, Any]] = []
        for blob in root.iter("Blob"):
            name = blob.findtext("Name") or ""
            if not name or name.endswith("/"):
                continue  # folder markers (hierarchical namespaces) aren't objects
            props = blob.find("Properties")

            def prop(field: str, props: Any = props) -> str | None:
                return props.findtext(field) if props is not None else None

            tier = prop("AccessTier")
            objects.append(StorageObject(key=name, size=int(prop("Content-Length") or 0),
                                         last_modified=_time(prop("Last-Modified")), etag=_etag(prop("Etag")),
                                         version=blob.findtext("VersionId"), storage_class=tier,
                                         archived=tier == "Archive", content_type=prop("Content-Type")))  # fmt: skip
        return ListPage(objects, root.findtext("NextMarker") or None)

    def head(self, config: dict[str, Any], key: str) -> StorageObject:
        account = Account.from_config(config)
        response = self._send(account, "HEAD", account.url(key))
        if response.status_code != 200:
            raise self._fail(response, key)
        return self._from_headers(key, response.headers)

    def read(self, config: dict[str, Any], key: str, start: int, end: int) -> Body:
        account = Account.from_config(config)
        response = self._send(
            account, "GET", account.url(key), headers={"x-ms-range": f"bytes={start}-{end}"}, stream=True
        )
        if response.status_code not in (200, 206):
            response.read()
            response.close()
            raise self._fail(response, key)
        return Body(response, end - start + 1)

    def write(self, config: dict[str, Any], key: str, stream: UploadStream, size: int, sha256: str) -> StorageObject:
        account = Account.from_config(config)
        if size <= SINGLE_PUT_MAX:
            md5 = hashlib.md5(usedforsecurity=False)
            for chunk in stream.chunks():
                md5.update(chunk)
            stream.seek(0)
            headers = {"x-ms-blob-type": "BlockBlob", "Content-Type": "application/octet-stream",
                       "Content-Length": str(size), "Content-MD5": base64.b64encode(md5.digest()).decode()}  # fmt: skip
            response = self._send(account, "PUT", account.url(key), headers=headers, content=iter(stream))
            if response.status_code != 201:
                raise self._fail(response, key)
            return self.head(config, key)
        block_size = max(BLOCK_SIZE, -(-size // MAX_BLOCKS))
        ids = []
        stream.seek(0)
        for index in range(-(-size // block_size)):
            block = stream.read(block_size)
            block_id = base64.b64encode(f"sonara-{index:08d}".encode()).decode()
            headers = {"Content-Length": str(len(block)),
                       "Content-MD5": base64.b64encode(hashlib.md5(block, usedforsecurity=False).digest()).decode()}  # fmt: skip
            response = self._send(account, "PUT", account.url(key), params={"comp": "block", "blockid": block_id},
                                  headers=headers, content=block)  # fmt: skip
            if response.status_code != 201:
                raise self._fail(response, key)
            ids.append(block_id)
        body = ('<?xml version="1.0" encoding="utf-8"?><BlockList>'
                + "".join(f"<Latest>{block_id}</Latest>" for block_id in ids) + "</BlockList>").encode()  # fmt: skip
        headers = {"Content-Type": "application/xml", "x-ms-blob-content-type": "application/octet-stream",
                   "Content-MD5": base64.b64encode(hashlib.md5(body, usedforsecurity=False).digest()).decode()}  # fmt: skip
        response = self._send(
            account, "PUT", account.url(key), params={"comp": "blocklist"}, headers=headers, content=body
        )
        if response.status_code != 201:
            raise self._fail(response, key)
        return self.head(config, key)

    def _copy_source(self, account: Account, key: str) -> str:
        source = account.url(key)
        return f"{source}?{account.sas}" if account.key is None and account.sas else source

    def copy(self, config: dict[str, Any], source_key: str, dest_key: str) -> StorageObject:
        account = Account.from_config(config)
        source = self._copy_source(account, source_key)
        pending = self._pending_copy(account, dest_key, account.url(source_key))
        if not pending:
            response = self._send(account, "PUT", account.url(dest_key), headers={"x-ms-copy-source": source})
            if response.status_code == 404 or response.headers.get("x-ms-error-code") == "CannotVerifyCopySource":
                raise ObjectNotFound(f"{source_key} doesn't exist in the container.")
            if response.status_code != 202:
                raise self._fail(response, dest_key)
            state = response.headers.get("x-ms-copy-status", "success")
        else:
            state = "pending"
        deadline = time.monotonic() + self.copy_wait_s
        delay = 0.25
        while state == "pending":
            if time.monotonic() > deadline:
                raise ProviderUnavailable(f"Azure is still copying to {dest_key}; Sonara will try again later.")
            time.sleep(delay)
            delay = min(delay * 2, 2.0)
            response = self._send(account, "HEAD", account.url(dest_key))
            if response.status_code != 200:
                raise self._fail(response, dest_key)
            state = response.headers.get("x-ms-copy-status", "success")
        if state != "success":
            raise ProviderUnavailable(f"Azure couldn't copy {source_key} ({state}).")
        return self.head(config, dest_key)

    def _pending_copy(self, account: Account, dest_key: str, source_url: str) -> bool:
        """True when a copy from the same source to ``dest_key`` is already running (a retry after a timeout)."""
        response = self._send(account, "HEAD", account.url(dest_key))
        if response.status_code != 200 or response.headers.get("x-ms-copy-status") != "pending":
            return False
        running = unquote(urlsplit(response.headers.get("x-ms-copy-source", "")).path)
        return running == unquote(urlsplit(source_url).path)

    def delete(self, config: dict[str, Any], key: str) -> None:
        account = Account.from_config(config)
        response = self._send(account, "DELETE", account.url(key))
        if response.status_code not in (200, 202, 404):  # deleting what's gone is fine
            raise self._fail(response, key)
        if response.status_code == 404 and response.headers.get("x-ms-error-code") == "ContainerNotFound":
            raise self._fail(response, key)
