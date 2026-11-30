# Azure Blob Storage

An official Sonara module that lets Sonara keep media in an Azure Blob Storage container. Each container (or folder inside one) you add becomes a storage location in Sonara, for a music library, backups, archives or replicas. It speaks the Blob service's REST API directly, signed with the account key (Shared Key) or authorized with a SAS token, with no Azure SDK inside.

Sonara reads, writes, copies and deletes blobs through this module, and streams them to listeners through itself (module locations never hand out direct links). Your music keeps its place in the library, its playlists and its history wherever the file lives.

## Setting it up in Azure

1. Create a storage account (Standard, general-purpose v2) and a **private** container (access level: Private). Sonara never needs public access.
2. Choose how Sonara signs in:
   - **A SAS token** (recommended: it covers one container and expires). In the container, **Shared access tokens**: permissions **Read, Add, Create, Write, Delete, List**, an expiry date you'll remember to renew, HTTPS only. Copy the **Blob SAS token** (`sp=…&st=…&se=…&spr=https&sv=…&sr=c&sig=…`).
   - **The account key**, from the storage account's **Access keys**. It opens every container in the account, so prefer a SAS token unless the account holds only Sonara's data.

## Setting it up in Sonara

1. Run the module next to Sonara (see [Running it](#running-it)).
2. In Sonara, open **Settings → Modules**, install **Azure Blob Storage** from the Sonara registry (or register it by its address, `http://azure-blob-storage:8080/manifest.json`), and enter the shared secret.
3. Grant the **`storage:adapter`** permission and enable the module.
4. Open **Settings → Storage → Add location** and choose the **Azure Blob Storage** adapter as the provider.
5. Fill in the account, container and the SAS token or account key, then **Test**. Sonara lists the container and, for read-write locations, writes, reads, copies and deletes a small test blob.
6. **Enable** the location, and use it for a library folder, routing rules, replicas or backups.

## Settings (per location)

| Setting | |
|---------|---|
| Storage account | The account name, as in `https://<account>.blob.core.windows.net`. |
| Container | The container's name. The location's prefix in Sonara is a folder (blob name prefix) inside it. |
| Account key | Leave empty when you use a SAS token. |
| SAS token | Leave empty when you use the account key. Paste the token only, without the address in front; a leading `?` is fine. When it expires, Sonara's calls fail with "access denied" until you enter a new one. |
| Endpoint suffix | `core.windows.net` for global Azure. For sovereign clouds, for example `core.chinacloudapi.cn` (Azure China) or `core.usgovcloudapi.net` (Azure Government). |

Keys and tokens are stored encrypted by Sonara and sent with each call.

## What it does

| Capability | How |
|------------|-----|
| `list` | List Blobs with a prefix; Azure's own marker is the cursor. Folder marker blobs (names ending in `/`) are left out. |
| `head` | Get Blob Properties: size, modification time, ETag, version and access tier. |
| `read`, `range_read` | Get Blob with `x-ms-range`. |
| `write` | Put Blob up to 64 MiB; above that, Put Block in 16 MiB blocks (larger blocks for very large files, so there are never more than 50,000) and Put Block List. Every request carries `Content-MD5`, which Azure checks, on top of the SHA-256 check Sonara's SDK has already made. |
| `server_side_copy` | Copy Blob inside Azure: the blob doesn't pass through Sonara. The module waits up to 25 seconds for a copy to finish; a longer one answers "unavailable", and Sonara's retry waits for the same copy instead of starting another. |
| `delete` | Delete Blob. Deleting a blob that's already gone counts as done. A blob with snapshots isn't deleted: Sonara never removes snapshots, so remove them in Azure first. |

- **Archive tier.** Blobs in the Archive tier are reported as archived (`storage_class: Archive`), and reading them answers "archived": rehydrate them in Azure first. The module doesn't start rehydration itself.
- **No usage report.** Azure has no quick way to tell a container's size without listing every blob, so `usage` isn't declared.
- **Outages fail safe.** A missing container answers "unavailable", never an empty listing, so Sonara never marks your library missing because of it.
- **Large uploads.** The SDK keeps each upload in a temporary file while it checks it, so give the container enough room in `/tmp` (or set `TMPDIR`) for your largest file. Uploads above 64 MiB hold one block (16 MiB or more) in memory at a time.
- **Credentials.** The account key only signs requests; it's never sent. A SAS token travels in request addresses, which never appear in logs or errors.
- **Google Cloud Storage** isn't a module: Sonara's own storage supports it through its S3-interoperable API with HMAC keys.

## Permissions

| Permission | Why |
|------------|-----|
| `storage:adapter` | Sonara stores media through the module and sends each location's settings, credentials included, with every storage call. |

## Running it

```yaml
services:
  azure-blob-storage:
    image: sonara-azure-blob-storage   # docker build -t sonara-azure-blob-storage azure-blob-storage
    restart: unless-stopped
    environment:
      SONARA_MODULE_SECRET: ${AZURE_BLOB_STORAGE_SECRET}   # openssl rand -base64 32, kept in .env
    networks: [sonara]
```

The module keeps no state: no volume is needed. Without a shared secret it refuses activation. `GET /sonara/v1/health` (signed) reports the number of storage calls and failures, with the last failure's error code.

## Development

```bash
pip install -e ".[test]"   # or: uv run --with pytest --with ../path/to/Sonara-SDK/python python -m pytest
pytest
```

The tests run the module through the SDK's harness against a fake Blob service (`httpx.MockTransport`), which checks every request's Shared Key signature or SAS token and every `Content-MD5`. The signing itself is checked against known answers computed with Microsoft's `azure-storage-blob`. Nothing leaves the machine.

## License

MIT. httpx is BSD-3-Clause and defusedxml is PSF-2.0.
