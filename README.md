# Official Sonara modules

The official modules for [Sonara](https://github.com/Open-Sonara/Sonara), the self-hosted music platform, maintained by the Sonara project. Community modules live in their authors' own repositories and are listed in the [community module registry](https://github.com/Open-Sonara/Sonara-Registry).

Modules for Sonara add features without changing Sonara itself. Each one runs as its own small web service, usually a container next to Sonara, and gets only the permissions an administrator grants it.

| Module | What it does | Built with |
|--------|--------------|------------|
| [listening-journal](listening-journal) | A daily listening journal: a sidebar page, a dashboard card, track actions, and a music service backed by a JSON file. The complete example to start from. | Python SDK |
| [shazam-recognition](shazam-recognition) | Identifies library tracks and microphone recordings with Shazam through the unofficial ShazamIO client. Optional; Shazam may change or block it at any time. | Python SDK, ShazamIO |

## Using a module

1. Build or pull its image and run it on the same network as Sonara. Each module's README has a compose snippet.
2. In Sonara, open **Administration → Modules** and register the module by its manifest address (for example `http://journal:8080/manifest.json`).
3. Review and grant the permissions it asks for, then enable it.

Sonara never installs or updates modules by itself.

## Writing a module

Writing your own? Build it in your own repository and submit it to the [community module registry](https://github.com/Open-Sonara/Sonara-Registry). This repository only takes modules the Sonara project maintains.

- Start from [listening-journal](listening-journal), or from scratch with the [Python or TypeScript SDK](https://github.com/Open-Sonara/Sonara-SDK).
- The protocol (manifest, signed requests, hooks, interface blocks, providers, recognition) is described in [Sonara's docs/MODULES.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/MODULES.md).

**Conventions for official modules:**
- **Folder:** one folder per module, named after it.
- **Contents:** each folder has its own `manifest.json`, `README.md`, `LICENSE`, `Dockerfile` and tests.
- **Checks:** the manifest must pass the SDK's `Manifest.check()`, or `checkManifest()` in TypeScript, and Sonara's `POST /api/v1/modules/validate`.
- **Permissions:** ask for only the permissions the module uses, and explain each one in its README.
- **Images:** run as a non-root user, keep state in a `/data` volume, and never need the Docker socket or host paths.

## The official module directory

This repository publishes Sonara's official module directory, [`registry.json`](registry.json). Point Sonara at it:

```bash
SONARA_OFFICIAL_MODULES_URL=https://raw.githubusercontent.com/Open-Sonara/Sonara-Modules/main/registry.json
SONARA_OFFICIAL_MODULES_PUBLIC_KEY=On9oem6eztY1RJrXERwLe7Vvu5dPBvmMs+63A0OsP9g=
```

Administrators then see these modules under **Administration → Modules**, marked **Official** once the signature checks out. Sonara never installs or updates modules by itself.

**Signing key:** the directory is signed with Ed25519. The public key is `On9oem6eztY1RJrXERwLe7Vvu5dPBvmMs+63A0OsP9g=` (also in [`registry.pub`](registry.pub)). With it set, Sonara refuses `registry.json` unless `registry.json.sig` matches, and checks each release manifest's signature.

**Publishing a release:**
1. Bump `version` in the module's `manifest.json`.
2. Run `python scripts/build_registry.py --release <module> --key <private key>`. It:
   - freezes the manifest, with `frontend/extension.json` merged in, as `<module>/releases/<version>/manifest.json`;
   - signs the release;
   - rebuilds `registry.json` and signs it into `registry.json.sig`.
   It needs `pip install cryptography`.
3. Commit the release, `registry.json` and `registry.json.sig` together.

Releases are never edited afterwards, because the directory publishes their checksums. CI checks that `registry.json` matches the releases and that its signature matches `registry.pub` (`--check`).

## Official and community modules

Sonara shows modules as **Official** only when they come from a signed directory that marks them so. Everything else counts as a community module. Community modules are listed in [Open-Sonara/Sonara-Registry](https://github.com/Open-Sonara/Sonara-Registry). The directory format and signing are described in [docs/MODULES.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/MODULES.md#community-module-directory).

## Licenses

Each module has its own license in its folder. Listening Journal is MIT.
