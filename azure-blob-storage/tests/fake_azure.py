"""A fake Blob service for the tests, served through httpx.MockTransport (no network): List Blobs, Get Blob
Properties, Get Blob with x-ms-range, Put Blob, Put Block, Put Block List, Copy Blob (optionally pending for a few
polls) and Delete Blob, with Shared Key or SAS authorization and Content-MD5 checks."""

from __future__ import annotations

import base64
import hashlib
import hmac
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import format_datetime
from urllib.parse import unquote, urlsplit
from xml.sax.saxutils import escape

import httpx

from module.azure import string_to_sign

ACCOUNT = "sonaratest"
KEY = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode()
SAS = "sv=2021-12-02&ss=b&srt=co&sp=racwdl&se=2030-01-01T00%3A00%3A00Z&sig=c2lnbmF0dXJl%2B%2Fxyz%3D"


@dataclass
class Blob:
    data: bytes
    modified: datetime = field(default_factory=lambda: datetime.now(UTC).replace(microsecond=0))
    tier: str = "Hot"
    copy_status: str | None = None
    copy_source: str | None = None
    snapshots: bool = False

    @property
    def etag(self) -> str:
        return '"0x' + hashlib.md5(self.data, usedforsecurity=False).hexdigest()[:16].upper() + '"'


class FakeAzure:
    def __init__(self, container: str = "music") -> None:
        self.container = container
        self.blobs: dict[str, Blob] = {}
        self.blocks: dict[str, dict[str, bytes]] = {}
        self.requests: list[httpx.Request] = []
        self.pending_polls = 0  # Copy Blob stays pending for this many HEADs of the destination
        self.transport = httpx.MockTransport(self.handle)

    @staticmethod
    def error(status: int, code: str) -> httpx.Response:
        return httpx.Response(
            status, headers={"x-ms-error-code": code}, content=f"<Error><Code>{code}</Code></Error>".encode()
        )

    def authorized(self, request: httpx.Request) -> bool:
        query = request.url.query.decode()
        if "sig=" in query:
            return query.endswith(SAS) and "authorization" not in request.headers
        given = request.headers.get("authorization", "")
        digest = hmac.new(base64.b64decode(KEY), string_to_sign(ACCOUNT, request).encode(), hashlib.sha256).digest()
        return hmac.compare_digest(given, f"SharedKey {ACCOUNT}:{base64.b64encode(digest).decode()}")

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host != f"{ACCOUNT}.blob.core.windows.net" or request.url.scheme != "https":
            return httpx.Response(400)
        if not self.authorized(request):
            return self.error(403, "AuthenticationFailed")
        path = request.url.raw_path.split(b"?", 1)[0].decode()
        container, _, name = unquote(path).lstrip("/").partition("/")
        if container != self.container:
            return self.error(404, "ContainerNotFound")
        params = {k: unquote(v) for k, _, v in (p.partition("=") for p in request.url.query.decode().split("&") if p)}
        if not name:
            return self.list(params)
        if request.method == "HEAD":
            return self.properties(name)
        if request.method == "GET":
            return self.get(name, request)
        if request.method == "PUT":
            return self.put(name, request, params)
        if request.method == "DELETE":
            blob = self.blobs.get(name)
            if blob is None:
                return self.error(404, "BlobNotFound")
            if blob.snapshots:
                return self.error(409, "SnapshotsPresent")
            del self.blobs[name]
            return httpx.Response(202)
        return httpx.Response(405)

    def list(self, params: dict[str, str]) -> httpx.Response:
        prefix, marker = params.get("prefix", ""), params.get("marker")
        limit = int(params.get("maxresults", "5000"))
        names = sorted(n for n in self.blobs if n.startswith(prefix) and (marker is None or n >= marker))
        page, rest = names[:limit], names[limit:]
        items = "".join(
            f"<Blob><Name>{escape(n)}</Name><Properties><Last-Modified>{format_datetime(b.modified, usegmt=True)}"
            f"</Last-Modified><Etag>{escape(b.etag)}</Etag><Content-Length>{len(b.data)}</Content-Length>"
            f"<Content-Type>application/octet-stream</Content-Type><BlobType>BlockBlob</BlobType>"
            f"<AccessTier>{b.tier}</AccessTier></Properties></Blob>"
            for n in page
            for b in [self.blobs[n]]
        )
        body = (f'<?xml version="1.0" encoding="utf-8"?><EnumerationResults ServiceEndpoint="https://{ACCOUNT}.blob.core.windows.net/" '
                f'ContainerName="{self.container}"><Prefix>{escape(prefix)}</Prefix><MaxResults>{limit}</MaxResults>'
                f"<Blobs>{items}</Blobs><NextMarker>{escape(rest[0]) if rest else ''}</NextMarker></EnumerationResults>")  # fmt: skip
        return httpx.Response(200, headers={"Content-Type": "application/xml"}, content=body.encode())

    def headers(self, blob: Blob) -> dict[str, str]:
        out = {"Content-Length": str(len(blob.data)), "ETag": blob.etag, "x-ms-access-tier": blob.tier,
               "Last-Modified": format_datetime(blob.modified, usegmt=True), "Content-Type": "application/octet-stream"}  # fmt: skip
        if blob.copy_status:
            out["x-ms-copy-status"] = blob.copy_status
            out["x-ms-copy-source"] = blob.copy_source or ""
        return out

    def properties(self, name: str) -> httpx.Response:
        blob = self.blobs.get(name)
        if blob is None:
            return httpx.Response(404, headers={"x-ms-error-code": "BlobNotFound"})
        if blob.copy_status == "pending":
            if self.pending_polls > 0:
                self.pending_polls -= 1
            else:
                blob.copy_status = "success"
        return httpx.Response(200, headers=self.headers(blob))

    def get(self, name: str, request: httpx.Request) -> httpx.Response:
        blob = self.blobs.get(name)
        if blob is None:
            return self.error(404, "BlobNotFound")
        if blob.tier == "Archive":
            return self.error(409, "BlobArchived")
        wanted = request.headers.get("x-ms-range")
        if not wanted:
            return httpx.Response(200, headers=self.headers(blob), stream=httpx.ByteStream(blob.data))
        first, _, last = wanted.removeprefix("bytes=").partition("-")
        start, end = int(first), min(int(last), len(blob.data) - 1)
        headers = self.headers(blob) | {"Content-Range": f"bytes {start}-{end}/{len(blob.data)}"}
        headers["Content-Length"] = str(end - start + 1)
        # a stream, as from the network (a Response made from content would be read already)
        return httpx.Response(206, headers=headers, stream=httpx.ByteStream(blob.data[start : end + 1]))

    def put(self, name: str, request: httpx.Request, params: dict[str, str]) -> httpx.Response:
        body = request.read()
        md5 = request.headers.get("content-md5")
        if md5 is not None and base64.b64decode(md5) != hashlib.md5(body, usedforsecurity=False).digest():
            return self.error(400, "Md5Mismatch")
        if params.get("comp") == "block":
            self.blocks.setdefault(name, {})[params["blockid"]] = body
            return httpx.Response(201)
        if params.get("comp") == "blocklist":
            ids = [part.split("</Latest>")[0] for part in body.decode().split("<Latest>")[1:]]
            staged = self.blocks.pop(name, {})
            self.blobs[name] = Blob(b"".join(staged[i] for i in ids))
            return httpx.Response(201)
        source = request.headers.get("x-ms-copy-source")
        if source is not None:
            source_name = unquote(urlsplit(source).path).lstrip("/").partition("/")[2]
            if source_name not in self.blobs:
                return self.error(404, "CannotVerifyCopySource")
            status = "pending" if self.pending_polls else "success"
            self.blobs[name] = Blob(self.blobs[source_name].data, copy_status=status, copy_source=source.split("?")[0])
            return httpx.Response(202, headers={"x-ms-copy-status": status, "x-ms-copy-id": "c1"})
        if request.headers.get("x-ms-blob-type") != "BlockBlob":
            return self.error(400, "InvalidHeaderValue")
        self.blobs[name] = Blob(body)
        return httpx.Response(201, headers={"ETag": self.blobs[name].etag})
