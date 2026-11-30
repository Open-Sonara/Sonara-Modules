"""The WebDAV storage provider: Sonara's storage calls as WebDAV requests (httpx).

* list: ``PROPFIND`` with ``Depth: 1``, walking the folders in key order. Pages are cut here, and the cursor is the
  last key returned, so the next page walks down to it again and goes on (no state kept between calls).
* head: ``PROPFIND`` with ``Depth: 0``. read: ``GET`` with ``Range``. write: ``PUT``, creating missing folders with
  ``MKCOL``. copy: ``COPY`` (on the server). delete: ``DELETE``. usage: the ``quota-used-bytes`` property.

Credentials stay in the request's ``Authorization`` header: they are never logged and never part of an error.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import ipaddress
import socket
import threading
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote, unquote, urljoin, urlsplit
from xml.etree.ElementTree import Element

import httpx
from defusedxml.ElementTree import fromstring
from sonara_sdk.storage import (
    AccessDenied,
    InvalidRequest,
    ListPage,
    ObjectNotFound,
    PreconditionFailed,
    ProviderUnavailable,
    QuotaExceeded,
    StorageError,
    StorageObject,
    TestResult,
    UploadStream,
    Usage,
)

DAV = "{DAV:}"
PROPS = ("resourcetype", "getcontentlength", "getlastmodified", "getetag", "getcontenttype")
PROPFIND = (
    '<?xml version="1.0" encoding="utf-8"?><d:propfind xmlns:d="DAV:"><d:prop>'
    + "".join(f"<d:{p}/>" for p in PROPS)
    + "</d:prop></d:propfind>"
).encode()
QUOTA = (
    b'<?xml version="1.0" encoding="utf-8"?><d:propfind xmlns:d="DAV:"><d:prop>'
    b"<d:quota-used-bytes/><d:quota-available-bytes/></d:prop></d:propfind>"
)
CHUNK = 1024 * 1024
CGNAT = ipaddress.ip_network("100.64.0.0/10")  # Tailscale and other overlay networks


@dataclass(frozen=True)
class Entry:
    name: str
    folder: bool
    info: StorageObject | None


def private_host(host: str, port: int) -> bool:
    """True when every address of ``host`` is on a private, loopback, link-local or overlay network."""
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ProviderUnavailable(f"The server name {host} can't be resolved.") from exc
        addresses = [ipaddress.ip_address(str(item[4][0]).split("%", 1)[0]) for item in found]
    return bool(addresses) and all(
        a.is_private or a.is_loopback or a.is_link_local or (a.version == 4 and a in CGNAT) for a in addresses
    )


def base_url(config: dict[str, Any]) -> str:
    """The folder address, checked: https, or http for a server on your own network; no user name in it."""
    url = str(config.get("base_url") or "").strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise InvalidRequest("The folder address must start with https:// and name a server.")
    if parts.username or parts.password:
        raise InvalidRequest("Put the user name and password in their own fields, not in the folder address.")
    if parts.query or parts.fragment:
        raise InvalidRequest("The folder address can't have ? or # parts.")
    if parts.scheme == "http" and not private_host(parts.hostname, parts.port or 80):
        raise InvalidRequest("http:// works only for servers on your own network. Use https:// for this server.")
    return url if url.endswith("/") else url + "/"


def _etag(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    return value[1:-1] if len(value) >= 2 and value[0] == value[-1] == '"' else value


def _time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _cursor(key: str) -> str:
    return base64.urlsafe_b64encode(key.encode("utf-8")).decode("ascii")


def _after(cursor: str | None) -> str | None:
    if not cursor:
        return None
    try:
        key = base64.b64decode(cursor.encode("ascii"), altchars=b"-_", validate=True).decode("utf-8")
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise InvalidRequest("The list cursor isn't one this module gave out.") from exc
    if not key:
        raise InvalidRequest("The list cursor isn't one this module gave out.")
    return key


class Body:
    """The bytes of a GET, as chunks; ``close()`` releases the connection even when nothing was read."""

    def __init__(self, response: httpx.Response, skip: int, length: int) -> None:
        self.response, self.skip, self.length = response, skip, length

    def __iter__(self) -> Iterator[bytes]:
        skip, length = self.skip, self.length
        try:
            for chunk in self.response.iter_raw(CHUNK):
                if skip:
                    dropped = min(skip, len(chunk))
                    chunk, skip = chunk[dropped:], skip - dropped
                if chunk:
                    chunk = chunk[:length]
                    length -= len(chunk)
                    yield chunk
                if length <= 0:
                    return
        except httpx.TransportError as exc:
            raise ProviderUnavailable("The WebDAV server stopped sending the file.") from exc
        finally:
            self.close()

    def close(self) -> None:
        self.response.close()


class WebDavStorage:
    """Sonara storage calls on a WebDAV folder. ``transport`` replaces the network (tests)."""

    def __init__(self, transport: httpx.BaseTransport | None = None, *, timeout: float = 30.0) -> None:
        self.transport = transport
        self.timeout = timeout
        self._clients: OrderedDict[str, httpx.Client] = OrderedDict()
        self._lock = threading.Lock()

    # --- connections -----------------------------------------------------------------------------------------
    def _client(self, config: dict[str, Any]) -> tuple[httpx.Client, str]:
        url = base_url(config)
        username, password = str(config.get("username") or ""), str(config.get("password") or "")
        cache = hashlib.sha256("\0".join((url, username, password)).encode()).hexdigest()
        with self._lock:
            client = self._clients.get(cache)
            if client is None:
                client = httpx.Client(auth=(username, password) if username else None, transport=self.transport,
                                      timeout=httpx.Timeout(self.timeout, connect=10.0), follow_redirects=False,
                                      headers={"User-Agent": "sonara-webdav-storage/1.0"})  # fmt: skip
                self._clients[cache] = client
                while len(self._clients) > 8:
                    self._clients.popitem(last=False)[1].close()
            else:
                self._clients.move_to_end(cache)
        return client, url

    def close(self) -> None:
        with self._lock:
            for client in self._clients.values():
                client.close()
            self._clients.clear()

    @staticmethod
    def _url(base: str, key: str) -> str:
        return base + quote(key, safe="/")

    def _send(
        self, client: httpx.Client, method: str, url: str, *, stream: bool = False, **kwargs: Any
    ) -> httpx.Response:
        try:
            request = client.build_request(method, url, **kwargs)
            return client.send(request, stream=stream)
        except httpx.TimeoutException as exc:
            raise ProviderUnavailable(f"{urlsplit(url).hostname} didn't answer in time.") from exc
        except httpx.TransportError as exc:
            raise ProviderUnavailable(f"{urlsplit(url).hostname} can't be reached.") from exc

    @staticmethod
    def _fail(response: httpx.Response, what: str) -> StorageError:
        status = response.status_code
        if status in (401, 403):
            return AccessDenied("The WebDAV server refused the user name or password, or this folder isn't theirs.")
        if status == 404:
            return ObjectNotFound(f"{what} doesn't exist on the WebDAV server.")
        if status == 412:
            return PreconditionFailed(f"The WebDAV server refused to change {what}.")
        if status == 423:
            return ProviderUnavailable(f"{what} is locked on the WebDAV server; try again later.")
        if status == 507:
            return QuotaExceeded("The WebDAV server has no space left.")
        if 300 <= status < 400:
            return ProviderUnavailable("The WebDAV server sent Sonara to another address. Use that address instead.")
        if status == 405:
            return ProviderUnavailable("The address doesn't accept WebDAV requests. Check the folder address.")
        return ProviderUnavailable(f"The WebDAV server answered {status} for {what}.")

    # --- PROPFIND --------------------------------------------------------------------------------------------
    def _propfind(self, client: httpx.Client, url: str, depth: str, body: bytes = PROPFIND) -> list[Element]:
        response = self._send(client, "PROPFIND", url, content=body,
                              headers={"Depth": depth, "Content-Type": "application/xml; charset=utf-8"})  # fmt: skip
        if response.status_code != 207:
            raise self._fail(response, "The folder" if url.endswith("/") else "The file")
        try:
            root = fromstring(response.content)
        except Exception as exc:  # defusedxml refuses entities; anything unreadable is the server's problem
            raise ProviderUnavailable("The WebDAV server sent an answer Sonara can't read.") from exc
        return list(root.iter(f"{DAV}response"))

    @staticmethod
    def _props(response: Element) -> dict[str, Element]:
        found: dict[str, Element] = {}
        for propstat in response.iter(f"{DAV}propstat"):
            status = propstat.findtext(f"{DAV}status") or ""
            if " 200" not in status:
                continue
            prop = propstat.find(f"{DAV}prop")
            for child in prop if prop is not None else []:
                if child.tag.startswith(DAV):
                    found[child.tag[len(DAV) :]] = child
        return found

    @staticmethod
    def _href_path(url: str, href: str) -> str:
        return unquote(urlsplit(urljoin(url, href)).path)

    def _entry(self, url: str, response: Element, key_of: str) -> Entry:
        props = self._props(response)
        kind = props.get("resourcetype")
        folder = kind is not None and kind.find(f"{DAV}collection") is not None
        if folder:
            return Entry(key_of.rstrip("/").rsplit("/", 1)[-1], True, None)
        size_text = (props["getcontentlength"].text or "0") if "getcontentlength" in props else "0"
        info = StorageObject(
            key=key_of,
            size=int(size_text.strip() or 0),
            last_modified=_time(props["getlastmodified"].text if "getlastmodified" in props else None),
            etag=_etag(props["getetag"].text if "getetag" in props else None),
            content_type=props["getcontenttype"].text if "getcontenttype" in props else None,
        )
        return Entry(key_of.rsplit("/", 1)[-1], False, info)

    def _children(self, client: httpx.Client, base: str, folder: str) -> list[Entry] | None:
        """The entries of ``folder`` (a key ending in / or ""), or None when it doesn't exist."""
        url = self._url(base, folder)
        try:
            responses = self._propfind(client, url, "1")
        except ObjectNotFound:
            return None
        own = unquote(urlsplit(url).path).rstrip("/")
        entries = []
        for response in responses:
            path = self._href_path(url, response.findtext(f"{DAV}href") or "").rstrip("/")
            if path == own or not path.startswith(own + "/"):
                continue  # the folder itself (or something outside it)
            name = path[len(own) + 1 :]
            if not name or "/" in name:
                continue
            entries.append(self._entry(url, response, folder + name))
        return entries

    def _exists(self, client: httpx.Client, base: str) -> bool:
        try:
            self._propfind(client, base, "0")
        except ObjectNotFound:
            return False
        return True

    def _walk(
        self, client: httpx.Client, base: str, folder: str, prefix: str, after: str | None
    ) -> Iterator[StorageObject]:
        """Every object under ``folder`` whose key starts with ``prefix`` and sorts after ``after``, in key order.

        Siblings sort by name, with / after folder names, which is the order of the full keys; a folder whose keys
        all sort before ``after`` is skipped without being read."""
        entries = self._children(client, base, folder)
        if entries is None:
            # a missing subfolder holds nothing; a missing base folder is an outage (an unmounted share, a moved
            # folder), never an empty library
            if folder and self._exists(client, base):
                return
            raise ProviderUnavailable("The folder doesn't exist on the WebDAV server. Check the folder address.")
        for entry in sorted(entries, key=lambda e: e.name + ("/" if e.folder else "")):
            key = folder + entry.name + ("/" if entry.folder else "")
            if entry.folder:
                if not (key.startswith(prefix) or prefix.startswith(key)):
                    continue
                if after is not None and not after.startswith(key) and key < after:
                    continue
                yield from self._walk(client, base, key, prefix, after)
            elif entry.info is not None and key.startswith(prefix) and (after is None or key > after):
                yield entry.info

    # --- the storage calls -----------------------------------------------------------------------------------
    def test(self, config: dict[str, Any], prefix: str) -> TestResult:
        client, base = self._client(config)
        try:
            self._propfind(client, base, "0")
        except ObjectNotFound:
            return TestResult(False, "The folder doesn't exist on the WebDAV server. Check the folder address.")
        self.list(config, prefix, None, 1)
        usage = self._usage(client, base) is not None
        host = urlsplit(base).hostname
        user = str(config.get("username") or "")
        detail = f"Connected to {host}" + (f" as {user}." if user else " without signing in.")
        return TestResult(True, detail, {"list": True, "usage": usage})

    def list(self, config: dict[str, Any], prefix: str, cursor: str | None, limit: int) -> ListPage:
        client, base = self._client(config)
        after = _after(cursor)
        folder = prefix.rsplit("/", 1)[0] + "/" if "/" in prefix else ""
        objects: list[StorageObject | dict[str, Any]] = []
        for info in self._walk(client, base, folder, prefix, after):
            objects.append(info)
            if len(objects) > limit:
                break
        if len(objects) > limit:
            page = objects[:limit]
            last = page[-1]
            return ListPage(page, _cursor(last.key if isinstance(last, StorageObject) else str(last["key"])))
        return ListPage(objects, None)

    def head(self, config: dict[str, Any], key: str) -> StorageObject:
        client, base = self._client(config)
        url = self._url(base, key)
        responses = self._propfind(client, url, "0")
        if not responses:
            raise ObjectNotFound(f"{key} doesn't exist on the WebDAV server.")
        entry = self._entry(url, responses[0], key)
        if entry.folder or entry.info is None:
            raise ObjectNotFound(f"{key} is a folder, not a file.")
        return entry.info

    def read(self, config: dict[str, Any], key: str, start: int, end: int) -> Body:
        client, base = self._client(config)
        response = self._send(client, "GET", self._url(base, key), stream=True,
                              headers={"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"})  # fmt: skip
        if response.status_code not in (200, 206):
            response.close()
            raise self._fail(response, key)
        # a server that ignores Range sends the whole file: skip to start
        return Body(response, start if response.status_code == 200 else 0, end - start + 1)

    def _mkcols(self, client: httpx.Client, base: str, key: str) -> None:
        """Create every missing folder above ``key``."""
        parts = key.split("/")[:-1]
        for depth in range(1, len(parts) + 1):
            folder = "/".join(parts[:depth]) + "/"
            response = self._send(client, "MKCOL", self._url(base, folder))
            if response.status_code not in (200, 201, 301, 405):  # 405: it exists already
                raise self._fail(response, f"The folder {folder}")

    def write(self, config: dict[str, Any], key: str, stream: UploadStream, size: int, sha256: str) -> StorageObject:
        client, base = self._client(config)
        url = self._url(base, key)
        # OC-Checksum: Nextcloud and ownCloud check it
        headers = {"Content-Length": str(size), "Content-Type": "application/octet-stream",
                   "OC-Checksum": f"SHA256:{sha256}"}  # fmt: skip
        for attempt in (1, 2):
            stream.seek(0)
            response = self._send(client, "PUT", url, content=iter(stream), headers=headers)
            if response.status_code in (200, 201, 204):
                return self.head(config, key)
            if response.status_code in (404, 409) and attempt == 1 and "/" in key:
                self._mkcols(client, base, key)  # 409: a parent folder is missing
                continue
            raise self._fail(response, key)
        raise ProviderUnavailable(f"The WebDAV server didn't take {key}.")

    def copy(self, config: dict[str, Any], source_key: str, dest_key: str) -> StorageObject:
        client, base = self._client(config)
        headers = {"Destination": self._url(base, dest_key), "Overwrite": "T", "Depth": "0"}
        for attempt in (1, 2):
            response = self._send(client, "COPY", self._url(base, source_key), headers=headers)
            if response.status_code in (200, 201, 204):
                return self.head(config, dest_key)
            if response.status_code == 409 and attempt == 1 and "/" in dest_key:
                self._mkcols(client, base, dest_key)
                continue
            raise self._fail(response, source_key)
        raise ProviderUnavailable(f"The WebDAV server didn't copy {source_key}.")

    def delete(self, config: dict[str, Any], key: str) -> None:
        client, base = self._client(config)
        response = self._send(client, "DELETE", self._url(base, key))
        if response.status_code not in (200, 202, 204, 404):  # deleting what's gone is fine
            raise self._fail(response, key)

    def _usage(self, client: httpx.Client, base: str) -> Usage | None:
        try:
            responses = self._propfind(client, base, "0", QUOTA)
        except (ObjectNotFound, ProviderUnavailable):
            return None
        props = self._props(responses[0]) if responses else {}
        used = props.get("quota-used-bytes")
        if used is None or not (used.text or "").strip().isdigit():
            return None
        return Usage(int((used.text or "0").strip()), None)

    def usage(self, config: dict[str, Any]) -> Usage | None:
        client, base = self._client(config)
        return self._usage(client, base)
