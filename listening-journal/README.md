# Listening Journal: an example Sonara module

A complete module built with the [Python SDK](https://github.com/Open-Sonara/Sonara-SDK/tree/main/python). Copy it as a starting point for your own.

**What it does:**
- **Journal page.** A sidebar destination (**Listening journal**) shows your plays for each of the last days, your most played track of each day and the tracks you pinned.
- **Dashboard card.** **Today's listening** shows plays today, the number of different tracks, and how many tracks arrived in the library this week.
- **Track menu items.** **Pin to journal** and **Unpin from journal**.
- **Music service.** **Journal catalog** searches and looks up tracks from a JSON file you put in the module's data volume, such as a list exported from somewhere else.

Plays only reach modules for people who turned on **Share my activity with modules** in their privacy settings. Everyone sees only their own journal.

## Layout

```
manifest.json             id, version, permissions, events, settings, provider
frontend/extension.json   sidebar item, dashboard card and track actions (merged into the manifest)
module/main.py            wires everything into a Module; serves /manifest.json
module/hooks.py           the journal: playback.completed and track.discovered, pins, atomic JSON storage
module/provider.py        the catalog behind search_tracks and get_track
module/settings.py        environment and the settings administrators save in Sonara
tests/                    end-to-end tests through the SDK's harness
Dockerfile                a small non-root image (installs the SDK from Open-Sonara/Sonara-SDK)
```

## Permissions it asks for

| Permission | Why |
|------------|-----|
| `library:read` | `track.discovered` events |
| `playback:read` | `playback.completed` events (only from people who share their activity) |
| `events:subscribe` | receiving events at all |

## Run it next to Sonara

```bash
docker build -t sonara-listening-journal listening-journal      # from the root of this repository
```

Add it to the same Docker network as Sonara, for example in `docker-compose.override.yml`:

```yaml
services:
  journal:
    image: sonara-listening-journal
    restart: unless-stopped
    environment:
      SONARA_MODULE_SECRET: ${JOURNAL_SECRET}   # openssl rand -base64 32, kept in .env
    volumes:
      - journal-data:/data
volumes:
  journal-data:
```

Then, as an administrator:
1. Open **Administration → Modules** and register a module by its manifest address.
2. Use `http://journal:8080/manifest.json`, and enter the same secret in **The module’s secret**.
3. Review and grant the permissions.
4. Enable it.

Sonara sends the module its service key when it is enabled, signed with the shared secret. Every request after that is signed, and the module refuses requests that aren't. A module started without `SONARA_MODULE_SECRET` refuses activation (anyone reaching it first could otherwise take it over) and says so in its log; you can also copy the secret Sonara shows on the module's Connection tab into the module instead.

**The catalog:** put `catalog.json` (or the file named in the module's settings) in the `journal-data` volume. The file is a list of tracks:

```json
[{ "id": "1", "title": "Open Road", "artists": ["Highway Band"], "album": "Somewhere", "duration_ms": 215000 }]
```

**Where the journal is kept:** in `journal.json` in the same volume. Plays older than 90 days are dropped.

## Develop and test

```bash
cd listening-journal
pip install "sonara-sdk @ git+https://github.com/Open-Sonara/Sonara-SDK#subdirectory=python" pytest
python -m pytest
JOURNAL_DATA_DIR=./data python -m module.main     # serves on :8080
```

## License

MIT, so you can reuse it in modules under any license.
