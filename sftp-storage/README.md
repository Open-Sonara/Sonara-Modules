# SFTP storage

An official Sonara module that lets Sonara keep media on any server you can reach over SFTP (SSH): a NAS, a seedbox, a VPS or a Hetzner Storage Box. Each folder you add becomes a storage location in Sonara, for a music library, backups, archives or replicas.

Sonara reads, writes and deletes files there through this module, and streams them to listeners through itself. Your music keeps its place in the library, its playlists and its history wherever the file lives.

## Setting it up in Sonara

1. Run the module next to Sonara (see [Running it](#running-it)).
2. Find the server's host key fingerprint, from a machine you trust:

   ```bash
   ssh-keyscan -p 22 nas.example.org 2>/dev/null | ssh-keygen -lf -
   # 256 SHA256:<43 characters> nas.example.org (ED25519)
   ```

   Copy the `SHA256:…` part. Compare it with what the server's administrator (or the provider's control panel) shows: that is what protects you from a server pretending to be yours.
3. In Sonara, open **Settings → Modules**, install **SFTP storage** from the Sonara registry (or register it by its address, `http://sftp-storage:8080/manifest.json`), and enter the shared secret.
4. Grant the **`storage:adapter`** permission and enable the module.
5. Open **Settings → Storage → Add location** and choose the **SFTP** adapter from SFTP storage as the provider.
6. Fill in the server, port, user name, a password or private key, the host key fingerprint and the folder, then **Test**. Sonara checks the host key, signs in, lists the folder, and for read-write locations writes, reads and deletes a small test file.
7. **Enable** the location, and use it for a library folder, routing rules, replicas or backups.

## Settings (per location)

| Setting | |
|---------|---|
| Server, Port | Host name or IP address, and the SSH port (22 by default). |
| User name | The account on the server. |
| Password | Leave empty when you use a private key. |
| Private key | An OpenSSH or PEM private key (Ed25519, ECDSA or RSA), the whole text with its `BEGIN` and `END` lines. With both a key and a password, the key is tried first. |
| Private key passphrase | Only when the key has one. |
| Host key fingerprint | **Required.** The server's `SHA256:` fingerprint. Separate several with spaces (for example the old and new key during a key change). |
| Folder on the server | For example `/srv/music`. Empty means the account's home folder. The location's prefix in Sonara is a folder inside it. |

Passwords, keys and passphrases are stored encrypted by Sonara and sent with each call.

## What it does

| Capability | How |
|------------|-----|
| `list` | Walks the folders in name order. The module cuts the pages itself; the cursor is the last file returned, so nothing is kept between calls. Symbolic links are skipped: they could loop or point outside the folder. |
| `head` | `stat`: size and modification time. SFTP has no ETag, so the module makes one from the two. |
| `read`, `range_read` | Seeks and reads ahead in windows of 8 MiB, so memory stays bounded however large the file is. |
| `write` | Creates missing folders, writes to a temporary name (`.<name>.sonara-<random>.part`) in the same folder, checks the size, and renames it into place (`posix-rename@openssh.com` where the server has it, else the old file is moved aside first and removed after). Sonara's SDK has already checked the upload's size and SHA-256. |
| `delete` | Removes the file. Deleting a file that's already gone counts as done. |

- **Host keys are always checked.** The module compares the server's key with the configured fingerprint before it sends any credential, and refuses a server whose key doesn't match. It never accepts a new key on its own. If the server offers several key types, the module tries each type until one matches.
- **No server-side copy.** SFTP has none, so the manifest doesn't declare `server_side_copy`, and Sonara copies by reading and writing. The module still answers copy calls, inside the module, over a second SFTP channel: the bytes travel between the module and the server only.
- **No usage report.** SFTP can't tell how much a folder holds without reading all of it, so `usage` isn't declared.
- **Outages fail safe.** If the folder on the server is missing (a disk that isn't mounted, a renamed folder), listing answers "unavailable", never an empty folder, so Sonara never marks your library missing because of it. A subfolder that doesn't exist yet simply holds nothing.
- **Connections** are reused per location (up to four idle ones, closed after two idle minutes).
- **Large uploads.** The SDK keeps each upload in a temporary file while it checks it, so give the container enough room in `/tmp` (or set `TMPDIR`) for your largest file.
- **Credentials** are never logged, and error messages never contain them.

## Permissions

| Permission | Why |
|------------|-----|
| `storage:adapter` | Sonara stores media through the module and sends each location's settings, credentials included, with every storage call. |

## Running it

```yaml
services:
  sftp-storage:
    image: sonara-sftp-storage   # docker build -t sonara-sftp-storage sftp-storage
    restart: unless-stopped
    environment:
      SONARA_MODULE_SECRET: ${SFTP_STORAGE_SECRET}   # openssl rand -base64 32, kept in .env
    networks: [sonara]
```

The module keeps no state: no volume is needed. Without a shared secret it refuses activation. `GET /sonara/v1/health` (signed) reports the number of storage calls and failures, with the last failure's error code.

## Why paramiko

The module uses [paramiko](https://www.paramiko.org/) rather than asyncssh. The SDK serves each call on its own thread, which matches paramiko's blocking API without running an event loop per call, and paramiko's server interface lets the tests run a real SFTP server in the test process. paramiko is LGPL-2.1: using it as a library from this MIT-licensed module is fine, and the image installs it unmodified from PyPI.

## Development

```bash
pip install -e ".[test]"   # or: uv run --with pytest --with ../path/to/Sonara-SDK/python python -m pytest
pytest
```

The tests run the module through the SDK's harness against an SFTP server in the test process (paramiko's server interface on 127.0.0.1, serving a temporary folder); nothing leaves the machine.

## License

MIT. paramiko is LGPL-2.1.
