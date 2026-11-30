# WebDAV storage

An official Sonara module that lets Sonara keep media on a WebDAV server: Nextcloud, ownCloud, a NAS with WebDAV turned on (Synology, QNAP, TrueNAS), Apache `mod_dav`, nginx or rclone `serve webdav`. Each folder you add becomes a storage location in Sonara, for a music library, backups, archives or replicas.

Sonara reads, writes, copies and deletes files there through this module, and streams them to listeners through itself (WebDAV locations never hand out direct links). Your music keeps its place in the library, its playlists and its history wherever the file lives.

## Setting it up in Sonara

1. Run the module next to Sonara (see [Running it](#running-it)).
2. In Sonara, open **Settings → Modules**, install **WebDAV storage** from the Sonara registry (or register it by its address, `http://webdav-storage:8080/manifest.json`), and enter the shared secret.
3. Grant the **`storage:adapter`** permission and enable the module.
4. Open **Settings → Storage → Add location** and choose the **WebDAV** adapter from WebDAV storage as the provider.
5. Fill in the folder address, user name and password, then **Test**. Sonara lists the folder, writes, reads and deletes a small test file (for read-write locations), and shows what works.
6. **Enable** the location, and use it for a library folder, routing rules, replicas or backups.

## Settings (per location)

| Setting | |
|---------|---|
| Folder address | The WebDAV address of the folder, for example `https://cloud.example.org/remote.php/dav/files/zoey/Music/` (Nextcloud) or `https://nas.local:5006/music/` (Synology). Use `https://`. `http://` works only when the server's addresses are all on your own network (private, loopback, link-local or Tailscale-style 100.64.0.0/10 addresses), and the module refuses it otherwise. The user name and password don't go in the address. |
| User name | Leave empty for servers without sign-in. |
| Password | Stored encrypted by Sonara and sent with each call. Use an app password where the server offers one (Nextcloud: **Settings → Security → Devices & sessions**). |

The location's prefix in Sonara is a folder inside this address, so one WebDAV account can hold several locations.

## What it does

| Capability | How |
|------------|-----|
| `list` | `PROPFIND` with `Depth: 1`, walking subfolders in name order. The module cuts the pages itself; the cursor is the last file returned, so nothing is kept between calls. |
| `head` | `PROPFIND` with `Depth: 0`: size, modification time, ETag and type. |
| `read`, `range_read` | `GET` with `Range`. Servers that ignore `Range` still work: the module skips to the start. |
| `write` | `PUT`, creating missing folders with `MKCOL`. Sonara's SDK has already checked the size and SHA-256 of the upload, and the module sends the checksum as `OC-Checksum` for Nextcloud and ownCloud. |
| `server_side_copy` | `COPY` on the server: the file doesn't pass through Sonara. |
| `delete` | `DELETE`. Deleting a file that's already gone counts as done. |
| `usage` | The `quota-used-bytes` property of the folder, when the server reports it (Nextcloud and ownCloud do). The test shows whether it's available. |

- **Outages fail safe.** If the folder address itself is missing (a share that isn't mounted, a renamed folder), listing answers "unavailable", never an empty folder, so Sonara never marks your library missing because of it. A subfolder that doesn't exist yet simply holds nothing.
- **Large uploads.** The SDK keeps each upload in a temporary file while it checks it, so give the container enough room in `/tmp` (or set `TMPDIR`) for your largest file.
- **Credentials** live only in the `Authorization` header of each request. They are never logged, and error messages never contain them.
- **No direct streaming.** WebDAV has no short-lived signed links, so Sonara streams these files through itself.

## Permissions

| Permission | Why |
|------------|-----|
| `storage:adapter` | Sonara stores media through the module and sends each location's settings, credentials included, with every storage call. |

## Running it

```yaml
services:
  webdav-storage:
    image: sonara-webdav-storage   # docker build -t sonara-webdav-storage webdav-storage
    restart: unless-stopped
    environment:
      SONARA_MODULE_SECRET: ${WEBDAV_STORAGE_SECRET}   # openssl rand -base64 32, kept in .env
    networks: [sonara]
```

The module keeps no state: no volume is needed. Without a shared secret it refuses activation. `GET /sonara/v1/health` (signed) reports the number of storage calls and failures, with the last failure's error code.

## Development

```bash
pip install -e ".[test]"   # or: uv run --with pytest --with ../path/to/Sonara-SDK/python python -m pytest
pytest
```

The tests run the module through the SDK's harness against a small WebDAV server in the test process (on 127.0.0.1); nothing leaves the machine.

## License

MIT. httpx is BSD-3-Clause and defusedxml is PSF-2.0.
