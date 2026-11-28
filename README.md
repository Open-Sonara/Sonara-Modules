# Sonara modules

Modules for [Sonara](https://github.com/Open-Sonara/Sonara), the self-hosted music platform. A module adds features without changing Sonara itself. It runs as its own small web service, usually a container next to Sonara, and gets only the permissions an administrator grants it.

| Module | What it does | Built with |
|--------|--------------|------------|
| [listening-journal](listening-journal) | A daily listening journal: a sidebar page, a dashboard card, track actions, and a music service backed by a JSON file. The complete example to start from. | Python SDK |

## Using a module

1. Build or pull its image and run it on the same network as Sonara. Each module's README has a compose snippet.
2. In Sonara, open **Administration → Modules** and register the module by its manifest address (for example `http://journal:8080/manifest.json`).
3. Review and grant the permissions it asks for, then enable it.

Sonara never installs or updates modules by itself.

## Writing a module

- Start from [listening-journal](listening-journal), or from scratch with the [Python or TypeScript SDK](https://github.com/Open-Sonara/Sonara-SDK).
- The protocol (manifest, signed requests, hooks, interface blocks, providers, recognition) is described in [Sonara's docs/MODULES.md](https://github.com/Open-Sonara/Sonara/blob/main/docs/MODULES.md).

**Conventions for this repository:**
- **Folder:** one folder per module, named after it.
- **Contents:** each folder has its own `manifest.json`, `README.md`, `LICENSE`, `Dockerfile` and tests.
- **Checks:** the manifest must pass the SDK's `Manifest.check()`, or `checkManifest()` in TypeScript, and Sonara's `POST /api/v1/modules/validate`.
- **Permissions:** ask for only the permissions the module uses, and explain each one in its README.
- **Images:** run as a non-root user, keep state in a `/data` volume, and never need the Docker socket or host paths.

## The community module directory

Sonara can read a signed directory of modules (`registry.json`) and offer them to administrators. The format and signing steps are in [docs/MODULES.md](https://github.com/Open-Sonara/Sonara/blob/main/docs/MODULES.md#community-module-directory). Modules here can be listed there once they have published images and https-hosted release manifests.

## Licenses

Each module has its own license in its folder. Listening Journal is MIT.
