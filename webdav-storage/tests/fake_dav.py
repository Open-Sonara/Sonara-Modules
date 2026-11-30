"""A small in-process WebDAV server for the tests: PROPFIND (depth 0 and 1), GET with Range, PUT, MKCOL, COPY and
DELETE over an in-memory tree under /dav/, with Basic authentication. It listens on 127.0.0.1 only."""

from __future__ import annotations

import base64
import threading
from datetime import UTC, datetime
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import quote, unquote, urlsplit
from xml.sax.saxutils import escape

ROOT = "/dav/"


class FakeDav:
    def __init__(
        self, *, username: str = "zoey", password: str = "app-pass+word/1", quota: int | None = 123456
    ) -> None:
        self.username, self.password, self.quota = username, password, quota
        self.files: dict[str, tuple[bytes, datetime]] = {}  # "Albums/a.flac" -> (data, modified)
        self.folders: set[str] = {""}  # "" is /dav/ itself; others end with /
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.ignore_range = False
        self.root_missing = False
        self._server: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}{ROOT}"

    def __enter__(self) -> FakeDav:
        dav = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _reply(self, status: int, body: bytes = b"", headers: dict[str, str] | None = None) -> None:
                self.send_response(status)
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _body(self) -> bytes:
                length = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(length) if length else b""

            def _key(self, path: str) -> str | None:
                path = unquote(urlsplit(path).path)
                if not path.startswith(ROOT) and path != ROOT.rstrip("/"):
                    return None
                return path[len(ROOT) :]

            def _do(self) -> None:
                dav.requests.append((self.command, self.path, dict(self.headers)))
                expected = "Basic " + base64.b64encode(f"{dav.username}:{dav.password}".encode()).decode()
                if self.headers.get("Authorization") != expected:
                    self._body()
                    self._reply(401, b"no", {"WWW-Authenticate": 'Basic realm="dav"'})
                    return
                key = self._key(self.path)
                if key is None:
                    self._body()
                    self._reply(404)
                    return
                getattr(self, "dav_" + self.command.lower())(key)

            do_PROPFIND = do_GET = do_PUT = do_MKCOL = do_COPY = do_DELETE = _do

            def _exists_folder(self, key: str) -> bool:
                if dav.root_missing:
                    return False
                return key in dav.folders or (key + "/") in dav.folders

            def _parent_ok(self, key: str) -> bool:
                parent = key.rstrip("/").rsplit("/", 1)[0] + "/" if "/" in key.rstrip("/") else ""
                return parent in dav.folders

            def _response(self, key: str, folder: bool) -> str:
                href = quote(ROOT + key, safe="/")
                if folder:
                    props = "<d:resourcetype><d:collection/></d:resourcetype>"
                    if dav.quota is not None and key == "":
                        props += f"<d:quota-used-bytes>{dav.quota}</d:quota-used-bytes>"
                else:
                    data, modified = dav.files[key]
                    props = (f"<d:resourcetype/><d:getcontentlength>{len(data)}</d:getcontentlength>"
                             f"<d:getlastmodified>{format_datetime(modified, usegmt=True)}</d:getlastmodified>"
                             f'<d:getetag>"{hash(data) & 0xFFFFFFFF:x}"</d:getetag>'
                             "<d:getcontenttype>audio/flac</d:getcontenttype>")  # fmt: skip
                missing = (
                    ""
                    if folder
                    else "<d:propstat><d:prop><d:quota-used-bytes/></d:prop><d:status>HTTP/1.1 404 Not Found</d:status></d:propstat>"
                )
                return (f"<d:response><d:href>{escape(href)}</d:href><d:propstat><d:prop>{props}</d:prop>"
                        f"<d:status>HTTP/1.1 200 OK</d:status></d:propstat>{missing}</d:response>")  # fmt: skip

            def dav_propfind(self, key: str) -> None:
                self._body()
                depth = self.headers.get("Depth", "infinity")
                if key in dav.files:
                    parts = [self._response(key, False)]
                elif self._exists_folder(key):
                    folder = key if key == "" or key.endswith("/") else key + "/"
                    parts = [self._response(folder, True)]
                    if depth == "1":
                        for name in sorted(dav.files):
                            rest = name[len(folder) :]
                            if name.startswith(folder) and "/" not in rest:
                                parts.append(self._response(name, False))
                        for name in sorted(dav.folders):
                            rest = name[len(folder) :].rstrip("/")
                            if name != folder and name.startswith(folder) and rest and "/" not in rest:
                                parts.append(self._response(name, True))
                    elif depth != "0":
                        self._reply(403)
                        return
                else:
                    self._reply(404)
                    return
                body = (
                    '<?xml version="1.0" encoding="utf-8"?><d:multistatus xmlns:d="DAV:">'
                    + "".join(parts)
                    + "</d:multistatus>"
                )
                self._reply(207, body.encode(), {"Content-Type": "application/xml; charset=utf-8"})

            def dav_get(self, key: str) -> None:
                if key not in dav.files:
                    self._reply(404)
                    return
                data = dav.files[key][0]
                wanted = self.headers.get("Range")
                if wanted and not dav.ignore_range:
                    first, _, last = wanted.removeprefix("bytes=").partition("-")
                    start, end = int(first), min(int(last) if last else len(data) - 1, len(data) - 1)
                    if start >= len(data):
                        self._reply(416, b"", {"Content-Range": f"bytes */{len(data)}"})
                        return
                    self._reply(206, data[start : end + 1], {"Content-Range": f"bytes {start}-{end}/{len(data)}"})
                    return
                self._reply(200, data)

            def dav_put(self, key: str) -> None:
                data = self._body()
                if not self._parent_ok(key):
                    self._reply(409)
                    return
                existed = key in dav.files
                dav.files[key] = (data, datetime.now(UTC).replace(microsecond=0))
                self._reply(204 if existed else 201)

            def dav_mkcol(self, key: str) -> None:
                self._body()
                folder = key if key.endswith("/") else key + "/"
                if folder in dav.folders or key in dav.files:
                    self._reply(405)
                elif not self._parent_ok(folder):
                    self._reply(409)
                else:
                    dav.folders.add(folder)
                    self._reply(201)

            def dav_copy(self, key: str) -> None:
                self._body()
                dest = self._key(self.headers.get("Destination") or "")
                if key not in dav.files:
                    self._reply(404)
                elif dest is None or not self._parent_ok(dest):
                    self._reply(409)
                elif dest in dav.files and self.headers.get("Overwrite") == "F":
                    self._reply(412)
                else:
                    existed = dest in dav.files
                    dav.files[dest] = (dav.files[key][0], datetime.now(UTC).replace(microsecond=0))
                    self._reply(204 if existed else 201)

            def dav_delete(self, key: str) -> None:
                self._body()
                if dav.files.pop(key, None) is None:
                    self._reply(404)
                else:
                    self._reply(204)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()

    def put(self, key: str, data: bytes) -> None:
        """Add a file (and its folders) directly."""
        parts = key.split("/")[:-1]
        for depth in range(1, len(parts) + 1):
            self.folders.add("/".join(parts[:depth]) + "/")
        self.files[key] = (data, datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC))
