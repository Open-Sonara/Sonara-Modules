"""An in-process SFTP server for the tests (paramiko's server interface over a folder), on 127.0.0.1 only.

It accepts a password and one public key, serves SFTP rooted at a temporary folder, and can offer several host keys
or leave out posix-rename@openssh.com.
"""

from __future__ import annotations

import os
import socket
import threading
from pathlib import Path
from typing import Any

import paramiko
from paramiko import SFTPAttributes, SFTPHandle, SFTPServer, SFTPServerInterface


class Auth(paramiko.ServerInterface):
    def __init__(self, fake: FakeSftp) -> None:
        self.fake = fake

    def check_auth_password(self, username: str, password: str) -> int:
        self.fake.auths.append(("password", username))
        ok = username == self.fake.username and password == self.fake.password
        return paramiko.AUTH_SUCCESSFUL if ok else paramiko.AUTH_FAILED

    def check_auth_publickey(self, username: str, key: paramiko.PKey) -> int:
        self.fake.auths.append(("publickey", username))
        ok = username == self.fake.username and self.fake.client_key is not None and key == self.fake.client_key
        return paramiko.AUTH_SUCCESSFUL if ok else paramiko.AUTH_FAILED

    def get_allowed_auths(self, username: str) -> str:
        return "password,publickey"

    def check_channel_request(self, kind: str, chanid: int) -> int:
        return paramiko.OPEN_SUCCEEDED


class Handle(SFTPHandle):
    def stat(self) -> Any:
        try:
            return SFTPAttributes.from_stat(os.fstat(self.readfile.fileno()))
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno)


def folder_server(root: Path, posix_rename: bool) -> type[SFTPServerInterface]:
    class Folder(SFTPServerInterface):
        def _real(self, path: str) -> str:
            return str(root) + self.canonicalize(path)

        def list_folder(self, path: str) -> Any:
            real = self._real(path)
            try:
                out = []
                for name in os.listdir(real):
                    attrs = SFTPAttributes.from_stat(os.lstat(os.path.join(real, name)))
                    attrs.filename = name
                    out.append(attrs)
                return out
            except OSError as exc:
                return SFTPServer.convert_errno(exc.errno)

        def stat(self, path: str) -> Any:
            try:
                return SFTPAttributes.from_stat(os.stat(self._real(path)))
            except OSError as exc:
                return SFTPServer.convert_errno(exc.errno)

        lstat = stat

        def open(self, path: str, flags: int, attr: Any) -> Any:
            real = self._real(path)
            flags |= getattr(os, "O_BINARY", 0)
            try:
                fd = os.open(real, flags, 0o644)
            except OSError as exc:
                return SFTPServer.convert_errno(exc.errno)
            mode = "wb" if flags & os.O_WRONLY else ("r+b" if flags & os.O_RDWR else "rb")
            handle = Handle(flags)
            handle.filename = real
            handle.readfile = handle.writefile = os.fdopen(fd, mode)
            return handle

        def remove(self, path: str) -> int:
            try:
                os.remove(self._real(path))
            except OSError as exc:
                return SFTPServer.convert_errno(exc.errno)
            return paramiko.SFTP_OK

        def rename(self, oldpath: str, newpath: str) -> int:
            if os.path.exists(self._real(newpath)):  # SFTP rename never replaces
                return paramiko.SFTP_FAILURE
            try:
                os.rename(self._real(oldpath), self._real(newpath))
            except OSError as exc:
                return SFTPServer.convert_errno(exc.errno)
            return paramiko.SFTP_OK

        def posix_rename(self, oldpath: str, newpath: str) -> int:
            if not posix_rename:
                return paramiko.SFTP_OP_UNSUPPORTED
            try:
                os.replace(self._real(oldpath), self._real(newpath))
            except OSError as exc:
                return SFTPServer.convert_errno(exc.errno)
            return paramiko.SFTP_OK

        def mkdir(self, path: str, attr: Any) -> int:
            try:
                os.mkdir(self._real(path))
            except OSError as exc:
                return SFTPServer.convert_errno(exc.errno)
            return paramiko.SFTP_OK

        def chattr(self, path: str, attr: Any) -> int:
            return paramiko.SFTP_OK

    return Folder


class FakeSftp:
    def __init__(self, root: Path, *, username: str = "zoey", password: str = "s3cret+pass/word",
                 host_keys: list[paramiko.PKey] | None = None, posix_rename: bool = True) -> None:  # fmt: skip
        self.root, self.username, self.password = root, username, password
        self.host_keys = host_keys or [paramiko.RSAKey.generate(2048)]
        self.client_key: paramiko.PKey | None = None
        self.posix_rename = posix_rename
        self.auths: list[tuple[str, str]] = []
        self.connections = 0
        self._listener = socket.socket()
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(16)
        self._transports: list[paramiko.Transport] = []
        self._stop = False

    @property
    def port(self) -> int:
        return int(self._listener.getsockname()[1])

    def __enter__(self) -> FakeSftp:
        threading.Thread(target=self._serve, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop = True
        self._listener.close()
        for transport in self._transports:
            transport.close()

    def _serve(self) -> None:
        while not self._stop:
            try:
                sock, _ = self._listener.accept()
            except OSError:
                return
            self.connections += 1
            transport = paramiko.Transport(sock)
            for key in self.host_keys:
                transport.add_server_key(key)
            transport.set_subsystem_handler("sftp", SFTPServer, folder_server(self.root, self.posix_rename))
            self._transports.append(transport)
            try:
                transport.start_server(server=Auth(self))
            except (paramiko.SSHException, EOFError, OSError):
                continue

    def fingerprint(self, index: int = 0) -> str:
        return str(self.host_keys[index].fingerprint)
