# Official Sonara modules

The official modules for [Sonara](https://github.com/Open-Sonara/Sonara), the self-hosted music platform, maintained by the Sonara project. They are listed, signed as official, in the [Sonara registry](https://github.com/Open-Sonara/Sonara-Registry) together with community modules, themes and templates.

Modules for Sonara add features without changing Sonara itself. Most run as their own small web service, usually a container next to Sonara; static modules only change the interface and need no service at all. Every module gets only the permissions an administrator grants it.

| Module | What it does | Built with |
|--------|--------------|------------|
| [listening-journal](listening-journal) | A daily listening journal: a sidebar page, a dashboard card, track actions, and a music service backed by a JSON file. The complete example to start from. | Python SDK |
| [shazam-recognition](shazam-recognition) | Identifies library tracks and microphone recordings with Shazam through the unofficial ShazamIO client. Optional; Shazam may change or block it at any time. | Python SDK, ShazamIO |
| [spectrum](spectrum) | A neon waveform seek bar and a spectrum visualizer, drawn in your theme's colors. A static module (no service) and a small example of custom components. | HTML, CSS, JavaScript |
| [webdav-storage](webdav-storage) | Storage locations on a WebDAV server (Nextcloud, ownCloud, a NAS, Apache): Sonara keeps libraries, backups, archives and replicas there. | Python SDK, httpx |
| [sftp-storage](sftp-storage) | Storage locations on any SFTP (SSH) server, with the host key always checked. | Python SDK, paramiko |
| [azure-blob-storage](azure-blob-storage) | Storage locations in an Azure Blob Storage container, with an account key or a SAS token, sovereign clouds included. | Python SDK, httpx |

**Storage locations without a module.** Sonara's own storage covers the local disk, SMB/CIFS and NFS shares mounted into its container, and S3-compatible services: Amazon S3, Cloudflare R2, Backblaze B2, Wasabi, MinIO, Garage and generic endpoints. **Google Cloud Storage** isn't a module either: Sonara supports it through Cloud Storage's S3-interoperable XML API with HMAC keys (the `gcs` flavor). The storage modules above add what S3 can't reach. They need Sonara 1.3 or later (Sonara Storage) and the `storage:adapter` permission; see [STORAGE.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/STORAGE.md).

## Using a module

1. Build or pull its image and run it on the same network as Sonara. Each module's README has a compose snippet. Static modules (like Spectrum) have nothing to run.
2. In Sonara, open **Administration → Modules** and install the module from the Sonara registry, or register it by its manifest address (for example `http://journal:8080/manifest.json`).
3. Review and grant the permissions it asks for, then enable it.

Sonara never installs or updates modules by itself.

## Writing a module

Writing your own? Build it in your own repository and submit it to the [community module registry](https://github.com/Open-Sonara/Sonara-Registry). This repository only takes modules the Sonara project maintains.

- Start from [listening-journal](listening-journal), or from scratch with the [Python or TypeScript SDK](https://github.com/Open-Sonara/Sonara-SDK).
- The protocol (manifest, signed requests, hooks, interface blocks, providers, recognition) is described in [Sonara's docs/MODULES.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/MODULES.md).

**Conventions for official modules:**
- **Folder:** one folder per module, named after it.
- **Contents:** each folder has its own `manifest.json`, `README.md`, `LICENSE`, and a `Dockerfile` and tests when it runs a service. Custom component files live in `assets/`; a release copies them to `releases/<version>/assets/` with their checksums.
- **Checks:** the manifest must pass the SDK's `Manifest.check()`, or `checkManifest()` in TypeScript, and Sonara's `POST /api/v1/modules/validate`.
- **Permissions:** ask for only the permissions the module uses, and explain each one in its README.
- **Images:** run as a non-root user, keep state in a `/data` volume, and never need the Docker socket or host paths.

## Publishing in the Sonara registry

Official modules are listed in the [Sonara registry](https://github.com/Open-Sonara/Sonara-Registry), where each entry carries an `official_signature` made with the official Ed25519 key (public key `On9oem6eztY1RJrXERwLe7Vvu5dPBvmMs+63A0OsP9g=`, also in [`registry.pub`](registry.pub)), and each release manifest is signed with it too.

**Publishing a release:**
1. Bump `version` in the module's `manifest.json`.
2. `python scripts/build_registry.py --release <module> --key <private key> --export ../Sonara-Registry/official`. It:
   - freezes the manifest, with `frontend/extension.json` merged in, as `<module>/releases/<version>/manifest.json`;
   - signs the release;
   - writes the module's signed registry entry to `Sonara-Registry/official/modules/<id>.json`.
   It needs `pip install cryptography`.
3. Commit the release here, then rebuild and sign the index in Sonara-Registry (`python scripts/build_registry.py --key <private key>`) and commit that.

Releases are never edited afterwards, because the registry publishes their checksums.

**The older official directory:** this repository still publishes [`registry.json`](registry.json) (registry_version 1, signed into `registry.json.sig`) for servers configured with `SONARA_OFFICIAL_MODULES_URL`. The same command keeps it current; `--check` verifies it.

## Official and community modules

Sonara shows modules as **Official** only when their registry entry carries a valid official signature (or, in the older setup, when they come from the signed official directory). Everything else counts as a community module. The directory format and signing are described in [docs/MODULES.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/MODULES.md#community-module-directory).

## Licenses

Each module has its own license in its folder. All of them are MIT.
