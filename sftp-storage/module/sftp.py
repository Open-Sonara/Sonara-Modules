"""The SFTP storage provider: Sonara's storage calls over SFTP (paramiko).

* The server's host key is checked against the configured SHA256 fingerprint before any credential is sent; a
  server whose key doesn't match is refused, never accepted.
* list walks the folders in key order (symbolic links are skipped); the cursor is the last key returned.
* head is ``stat``; read seeks and reads in windows of 8 MiB; write goes to a temporary name in the same folder and is
  renamed into place; copy reads and writes inside the module (SFTP has no server-side copy); delete removes.

Connections are pooled per location (at most four idle ones, closed after two idle minutes). Credentials are never
logged and never part of an error.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import io
import posixpath
import secrets
import socket
import stat
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import paramiko
from sonara_sdk.storage import (
    AccessDenied,
    InvalidRequest,
    ListPage,
    ObjectNotFound,
    ProviderUnavailable,
    QuotaExceeded,
    StorageError,
    StorageObject,
    TestResult,
    UploadStream,
)

CHUNK = 1024 * 1024
WINDOW = 8  # chunks read ahead at a time
IDLE_S = 120
MAX_IDLE = 4
# Host key algorithm families: the default negotiation, then each family on its own, until the fingerprint matches.
KEY_FAMILIES: tuple[tuple[str, ...], ...] = (
    ("ssh-ed25519",),
    ("ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521"),
    ("rsa-sha2-512", "rsa-sha2-256", "ssh-rsa"),
)
KEY_CLASSES: tuple[type[paramiko.PKey], ...] = (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey)

Connector = Callable[[str, int, float], socket.socket]


def tcp_connect(host: str, port: int, timeout: float) -> socket.socket:
    return socket.create_connection((host, port), timeout=timeout)


def fingerprints(value: Any) -> set[str]:
    """The configured SHA256 fingerprints, normalized (no ``SHA256:`` prefix, no padding)."""
    found = set()
    for item in str(value or "").replace(",", " ").split():
        text = item.strip()
        if text.upper().startswith("SHA256:"):
            text = text[7:]
        text = text.rstrip("=")
        if len(text) != 43 or not all(c.isalnum() or c in "+/" for c in text):
            raise InvalidRequest(
                "The host key fingerprint must be a SHA256 fingerprint (SHA256:…), as "
                "ssh-keyscan host | ssh-keygen -lf - shows it."
            )
        found.add(text)
    if not found:
        raise InvalidRequest("The host key fingerprint is required: Sonara never connects to an unverified server.")
    return found


def _fingerprint(key: paramiko.PKey) -> str:
    return str(key.fingerprint).removeprefix("SHA256:").rstrip("=")


def load_key(text: str, passphrase: str | None) -> paramiko.PKey:
    for cls in KEY_CLASSES:
        try:
            return cls.from_private_key(io.StringIO(text), password=passphrase or None)
        except paramiko.PasswordRequiredException as exc:
            raise InvalidRequest("The private key needs its passphrase.") from exc
        except (paramiko.SSHException, ValueError, TypeError, IndexError):
            continue
    raise InvalidRequest("The private key can't be read. Use an OpenSSH or PEM private key, with its passphrase.")


@dataclass(frozen=True)
class Target:
    host: str
    port: int
    username: str
    password: str
    key_text: str
    passphrase: str
    fingerprints: frozenset[str]
    root: str

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> Target:
        host = str(config.get("host") or "").strip()
        if not host or any(c in host for c in "/@ \t"):
            raise InvalidRequest("The server is a host name or IP address.")
        port = config.get("port", 22)
        if isinstance(port, bool) or not isinstance(port, int | float) or not 1 <= int(port) <= 65535:
            raise InvalidRequest("The port is a number from 1 to 65535.")
        username = str(config.get("username") or "")
        if not username:
            raise InvalidRequest("The user name is required.")
        password, key_text = str(config.get("password") or ""), str(config.get("private_key") or "")
        if not password and not key_text:
            raise InvalidRequest("Enter a password or a private key.")
        root = str(config.get("base_path") or "").strip().replace("\\", "/")
        if ".." in root.split("/"):
            raise InvalidRequest("The folder on the server can't contain .. segments.")
        root = root.rstrip("/") if root not in ("", "/") else root
        return cls(host, int(port), username, password, key_text, str(config.get("private_key_passphrase") or ""),
                   frozenset(fingerprints(config.get("host_key_fingerprint"))), root or ".")  # fmt: skip

    @property
    def pool_key(self) -> str:
        parts = (self.host, str(self.port), self.username, self.password, self.key_text, self.passphrase,
                 " ".join(sorted(self.fingerprints)))  # fmt: skip
        return hashlib.sha256("\0".join(parts).encode()).hexdigest()

    def path(self, key: str) -> str:
        return posixpath.join(self.root, key) if key else self.root


@dataclass
class Connection:
    transport: paramiko.Transport
    sftp: paramiko.SFTPClient
    used: float = field(default_factory=time.monotonic)

    def alive(self) -> bool:
        return self.transport.is_active()

    def close(self) -> None:
        try:
            self.sftp.close()
        finally:
            self.transport.close()


def _storage_error(exc: BaseException, what: str) -> StorageError:
    if isinstance(exc, StorageError):
        return exc
    if isinstance(exc, FileNotFoundError):
        return ObjectNotFound(f"{what} doesn't exist on the SFTP server.")
    if isinstance(exc, PermissionError):
        return AccessDenied(f"The SFTP server doesn't let this account use {what}.")
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return QuotaExceeded("The SFTP server has no space left.")
    if isinstance(exc, paramiko.SSHException | EOFError | socket.error):
        return ProviderUnavailable("The connection to the SFTP server failed.")
    if isinstance(exc, OSError):  # a generic SFTP failure: the server's own short text, never a credential
        detail = str(exc.strerror or exc.args[0] if exc.args else "failure")[:120]
        return ProviderUnavailable(f"The SFTP server refused the operation on {what} ({detail}).")
    return ProviderUnavailable("The SFTP server can't be used right now.")


def ranged(file: paramiko.SFTPFile, start: int, end: int) -> Iterator[bytes]:
    """Bytes ``start``..``end`` (inclusive) of an open file, read ahead in windows of 8 MiB (bounded memory)."""
    offset = start
    while offset <= end:
        stop = min(end + 1, offset + WINDOW * CHUNK)
        window = [(o, min(CHUNK, stop - o)) for o in range(offset, stop, CHUNK)]
        for data in file.readv(window):
            yield bytes(data)
        offset = stop


class Reader:
    """A ranged read: chunks of the file, in windows; ``close()`` closes the file and returns the connection."""

    def __init__(self, file: paramiko.SFTPFile, start: int, end: int, release: Callable[[bool], None]) -> None:
        self.file, self.start, self.end, self._release = file, start, end, release
        self._closed = False

    def __iter__(self) -> Iterator[bytes]:
        broken = False
        try:
            yield from ranged(self.file, self.start, self.end)
        except Exception as exc:
            broken = True
            raise _storage_error(exc, "the file") from None
        finally:
            self.close(broken)

    def close(self, broken: bool = False) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.file.close()
        except Exception:
            broken = True
        self._release(broken)


class SftpStorage:
    """Sonara storage calls on an SFTP folder. ``connect`` replaces the network (tests)."""

    def __init__(self, connect: Connector = tcp_connect, *, timeout: float = 15.0) -> None:
        self.connect, self.timeout = connect, timeout
        self._idle: dict[str, list[Connection]] = {}
        self._families: dict[tuple[str, int], tuple[str, ...] | None] = {}
        self._lock = threading.Lock()

    # --- connections -----------------------------------------------------------------------------------------
    def _handshake(self, target: Target, family: tuple[str, ...] | None) -> paramiko.Transport:
        try:
            sock = self.connect(target.host, target.port, self.timeout)
        except OSError as exc:
            raise ProviderUnavailable(f"{target.host}:{target.port} can't be reached.") from exc
        transport = paramiko.Transport(sock)
        transport.banner_timeout = transport.handshake_timeout = self.timeout
        if family is not None:
            options = transport.get_security_options()
            allowed = [k for k in family if k in options.key_types]
            if not allowed:
                transport.close()
                raise paramiko.SSHException("no host key type of this family")
            options.key_types = allowed
        try:
            transport.start_client(timeout=self.timeout)
        except Exception:
            transport.close()
            raise
        return transport

    def _verified(self, target: Target) -> paramiko.Transport:
        """A transport whose host key matches a configured fingerprint (before any credential is sent)."""
        place = (target.host, target.port)
        tries: list[tuple[str, ...] | None] = [None, *KEY_FAMILIES]
        if place in self._families:  # the family that matched last time goes first
            tries.insert(0, self._families[place])
        seen: list[str] = []
        offered: set[str] = set()
        for family in tries:
            if family is not None and offered & set(family):
                continue  # this family's key was already checked
            try:
                transport = self._handshake(target, family)
            except paramiko.SSHException:
                continue  # the server has no key of this family (or the handshake failed): try the next
            except EOFError as exc:
                raise ProviderUnavailable(f"{target.host} closed the connection during the handshake.") from exc
            key = transport.get_remote_server_key()
            got = _fingerprint(key)
            if got in target.fingerprints:
                self._families[place] = family
                return transport
            offered.add(key.get_name())
            seen.append(f"SHA256:{got}")
            transport.close()
        self._families.pop(place, None)
        if seen:
            raise AccessDenied(f"The server's host key ({', '.join(dict.fromkeys(seen))}) doesn't match the fingerprint "
                               "in the settings. If the server's key changed on purpose, update the fingerprint.")  # fmt: skip
        raise ProviderUnavailable(f"The SSH handshake with {target.host} failed.")

    def _open(self, target: Target) -> Connection:
        transport = self._verified(target)
        try:
            authenticated = False
            if target.key_text:
                try:
                    transport.auth_publickey(target.username, load_key(target.key_text, target.passphrase))
                    authenticated = True
                except paramiko.AuthenticationException:
                    if not target.password:
                        raise
            if not authenticated:
                transport.auth_password(target.username, target.password)
            sftp = paramiko.SFTPClient.from_transport(transport)
            if sftp is None:
                raise ProviderUnavailable("The server doesn't offer SFTP.")
            channel = sftp.get_channel()
            if channel is not None:
                channel.settimeout(self.timeout * 2)
            return Connection(transport, sftp)
        except paramiko.AuthenticationException as exc:
            transport.close()
            raise AccessDenied("The SFTP server refused the user name, password or key.") from exc
        except StorageError:
            transport.close()
            raise
        except (paramiko.SSHException, EOFError, OSError) as exc:
            transport.close()
            raise ProviderUnavailable(f"The SFTP session with {target.host} couldn't start.") from exc

    def _acquire(self, target: Target) -> Connection:
        now = time.monotonic()
        with self._lock:
            for key, idle in list(self._idle.items()):  # close what has been idle too long
                for conn in [c for c in idle if now - c.used > IDLE_S]:
                    idle.remove(conn)
                    conn.close()
                if not idle:
                    del self._idle[key]
            pool = self._idle.get(target.pool_key, [])
            while pool:
                conn = pool.pop()
                if conn.alive():
                    return conn
                conn.close()
        return self._open(target)

    def _release(self, target: Target, conn: Connection, broken: bool) -> None:
        if broken or not conn.alive():
            conn.close()
            return
        conn.used = time.monotonic()
        with self._lock:
            pool = self._idle.setdefault(target.pool_key, [])
            if len(pool) < MAX_IDLE:
                pool.append(conn)
                return
        conn.close()

    @contextmanager
    def _session(
        self, config: dict[str, Any], what: str = "the folder"
    ) -> Iterator[tuple[Target, paramiko.SFTPClient]]:
        target = Target.from_config(config)
        conn = self._acquire(target)
        broken = False
        try:
            yield target, conn.sftp
        except StorageError:
            raise
        except Exception as exc:
            broken = isinstance(exc, paramiko.SSHException | EOFError | socket.error)
            raise _storage_error(exc, what) from None
        finally:
            self._release(target, conn, broken)

    def close(self) -> None:
        with self._lock:
            for idle in self._idle.values():
                for conn in idle:
                    conn.close()
            self._idle.clear()

    # --- helpers ---------------------------------------------------------------------------------------------
    @staticmethod
    def _object(key: str, attrs: paramiko.SFTPAttributes) -> StorageObject:
        size, mtime = int(attrs.st_size or 0), int(attrs.st_mtime or 0)
        # SFTP has no ETag: size and modification time change whenever the file does
        return StorageObject(
            key=key, size=size, last_modified=datetime.fromtimestamp(mtime, UTC), etag=f"{mtime:x}-{size:x}"
        )

    def _walk(self, sftp: paramiko.SFTPClient, target: Target, folder: str, prefix: str,
              after: str | None) -> Iterator[StorageObject]:  # fmt: skip
        try:
            entries = sftp.listdir_attr(target.path(folder.rstrip("/")))
        except FileNotFoundError:
            # a missing subfolder holds nothing; a missing base folder is an outage, never an empty library
            if folder and self._exists(sftp, target.root):
                return
            raise ProviderUnavailable(
                "The folder doesn't exist on the SFTP server. Check the folder setting."
            ) from None
        items = []
        for entry in entries:
            mode = entry.st_mode or 0
            if entry.filename in (".", "..") or stat.S_ISLNK(mode):
                continue  # links are skipped: they could loop or point outside the folder
            if stat.S_ISDIR(mode) or stat.S_ISREG(mode):
                items.append((entry.filename + ("/" if stat.S_ISDIR(mode) else ""), entry))
        for name, entry in sorted(items, key=lambda item: item[0]):
            key = folder + name
            if name.endswith("/"):
                if not (key.startswith(prefix) or prefix.startswith(key)):
                    continue
                if after is not None and not after.startswith(key) and key < after:
                    continue
                yield from self._walk(sftp, target, key, prefix, after)
            elif key.startswith(prefix) and (after is None or key > after):
                yield self._object(key, entry)

    @staticmethod
    def _exists(sftp: paramiko.SFTPClient, path: str) -> bool:
        try:
            sftp.stat(path)
        except FileNotFoundError:
            return False
        return True

    @staticmethod
    def _mkdirs(sftp: paramiko.SFTPClient, target: Target, key: str) -> None:
        parts = key.split("/")[:-1]
        for depth in range(1, len(parts) + 1):
            path = target.path("/".join(parts[:depth]))
            try:
                if not stat.S_ISDIR(sftp.stat(path).st_mode or 0):
                    raise InvalidRequest(f"{'/'.join(parts[:depth])} is a file, not a folder.")
            except FileNotFoundError:
                try:
                    sftp.mkdir(path)
                except OSError:
                    if not SftpStorage._exists(sftp, path):  # someone else may have made it meanwhile
                        raise

    @staticmethod
    def _replace(sftp: paramiko.SFTPClient, temp: str, path: str) -> None:
        """Rename ``temp`` over ``path``: posix-rename where the server has it, else move the old file aside first."""
        try:
            sftp.posix_rename(temp, path)
            return
        except (FileNotFoundError, PermissionError):
            raise
        except OSError:
            pass  # the server lacks posix-rename@openssh.com
        aside = None
        if SftpStorage._exists(sftp, path):
            aside = f"{path}.sonara-{secrets.token_hex(4)}.old"
            sftp.rename(path, aside)
        try:
            sftp.rename(temp, path)
        except Exception:
            if aside is not None:
                sftp.rename(aside, path)
            raise
        if aside is not None:
            sftp.remove(aside)

    def _upload(self, sftp: paramiko.SFTPClient, target: Target, key: str, chunks: Iterator[bytes], size: int) -> None:
        self._mkdirs(sftp, target, key)
        path = target.path(key)
        folder, name = posixpath.split(path)
        temp = posixpath.join(folder, f".{name}.sonara-{secrets.token_hex(6)}.part")
        try:
            with sftp.open(temp, "wb") as file:
                file.set_pipelined(True)
                for chunk in chunks:
                    file.write(chunk)
            written = sftp.stat(temp).st_size
            if written != size:
                raise ProviderUnavailable(f"The SFTP server stored {written} of {size} bytes.")
            self._replace(sftp, temp, path)
        except BaseException:
            with contextlib.suppress(Exception):  # the upload's own error matters, not the clean-up's
                sftp.remove(temp)
            raise

    # --- the storage calls -----------------------------------------------------------------------------------
    def test(self, config: dict[str, Any], prefix: str) -> TestResult:
        with self._session(config) as (target, sftp):
            if not self._exists(sftp, target.root):
                return TestResult(False, "The folder doesn't exist on the SFTP server. Check the folder setting.")
            list(self._walk_page(sftp, target, prefix, None, 1))
            return TestResult(True, f"Connected to {target.host} as {target.username}; the host key matches.",
                              {"list": True})  # fmt: skip

    def _walk_page(self, sftp: paramiko.SFTPClient, target: Target, prefix: str, after: str | None,
                   limit: int) -> list[StorageObject]:  # fmt: skip
        folder = prefix.rsplit("/", 1)[0] + "/" if "/" in prefix else ""
        found: list[StorageObject] = []
        for info in self._walk(sftp, target, folder, prefix, after):
            found.append(info)
            if len(found) > limit:
                break
        return found

    def list(self, config: dict[str, Any], prefix: str, cursor: str | None, limit: int) -> ListPage:
        after = _after(cursor)
        with self._session(config) as (target, sftp):
            found = self._walk_page(sftp, target, prefix, after, limit)
        if len(found) > limit:
            page: list[StorageObject | dict[str, Any]] = list(found[:limit])
            return ListPage(page, _cursor(found[limit - 1].key))
        return ListPage(list(found), None)

    def head(self, config: dict[str, Any], key: str) -> StorageObject:
        with self._session(config, key) as (target, sftp):
            attrs = sftp.stat(target.path(key))
        if not stat.S_ISREG(attrs.st_mode or 0):
            raise ObjectNotFound(f"{key} isn't a file.")
        return self._object(key, attrs)

    def read(self, config: dict[str, Any], key: str, start: int, end: int) -> Reader:
        target = Target.from_config(config)
        conn = self._acquire(target)
        try:
            file = conn.sftp.open(target.path(key), "rb")
        except Exception as exc:
            self._release(target, conn, isinstance(exc, paramiko.SSHException | EOFError | socket.error))
            raise _storage_error(exc, key) from None
        return Reader(file, start, end, lambda broken: self._release(target, conn, broken))

    def write(self, config: dict[str, Any], key: str, stream: UploadStream, size: int, sha256: str) -> StorageObject:
        with self._session(config, key) as (target, sftp):
            self._upload(sftp, target, key, stream.chunks(), size)
        return self.head(config, key)

    def copy(self, config: dict[str, Any], source_key: str, dest_key: str) -> StorageObject:
        """Read and write inside the module: SFTP has no server-side copy (the bytes don't pass through Sonara)."""
        with self._session(config, source_key) as (target, sftp):
            size = int(sftp.stat(target.path(source_key)).st_size or 0)
            # read on a second SFTP channel: paramiko drops write acknowledgements that arrive while the same
            # channel waits for read data, which would leave the pipelined writes waiting forever
            channel = sftp.get_channel()
            reader = paramiko.SFTPClient.from_transport(channel.get_transport()) if channel is not None else None
            if reader is None:
                raise ProviderUnavailable("The SFTP server didn't open a second channel for the copy.")
            try:
                with reader.open(target.path(source_key), "rb") as source:
                    self._upload(sftp, target, dest_key, ranged(source, 0, size - 1), size)
            finally:
                reader.close()
        return self.head(config, dest_key)

    def delete(self, config: dict[str, Any], key: str) -> None:
        with self._session(config, key) as (target, sftp):
            try:
                sftp.remove(target.path(key))
            except FileNotFoundError:
                return  # deleting what's gone is fine


def _cursor(key: str) -> str:
    import base64

    return base64.urlsafe_b64encode(key.encode("utf-8")).decode("ascii")


def _after(cursor: str | None) -> str | None:
    import base64
    import binascii

    if not cursor:
        return None
    try:
        key = base64.b64decode(cursor.encode("ascii"), altchars=b"-_", validate=True).decode("utf-8")
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise InvalidRequest("The list cursor isn't one this module gave out.") from exc
    if not key:
        raise InvalidRequest("The list cursor isn't one this module gave out.")
    return key
