# Shazam recognition (unofficial)

An official Sonara module that identifies music with Shazam through [ShazamIO](https://github.com/shazamio/ShazamIO), an unofficial client for Shazam's private API:

- **library tracks** Sonara can't identify itself (after its own fingerprint database and AcoustID, before the paid services);
- **microphone recordings** from "Identify a song" in Sonara.

> **Unofficial.** Shazam (Apple) doesn't offer a public API for this. ShazamIO uses the same endpoint as Shazam's apps, so Shazam can change or block it at any time, and using it may not be allowed by Shazam's terms. The module is off until an administrator registers it, and Sonara never depends on it.

## What it sends where

- Sonara sends the module a short MP3 clip (about 15 seconds of a track, or the microphone recording) — only when an administrator granted **`recognition:audio`**.
- The module computes Shazam's signature from the clip locally (`shazamio_core`) and sends that signature to Shazam. Shazam sees your server's IP address.
- Nothing is stored: no clips, no answers.

## Permissions

| Permission | Why |
|------------|-----|
| `recognition:audio` | Shazam identifies audio, not Sonara's Chromaprint fingerprints. Without it the module receives only fingerprints and answers "nothing found". |

## Settings

| Setting | Default | |
|---------|---------|---|
| Identify library tracks | on | Off: only microphone recordings go to Shazam. |
| Confidence given to Shazam's answers | 0.85 | Shazam gives no score. Below Sonara's auto-apply score (0.9 by default) every answer waits for review. |
| Reject uncertain library answers | on | Drops answers whose match is skewed in time or pitch (ShazamIO's `max_skew=0.001`), which are more often wrong. Microphone recordings are never filtered. |
| Language of the answers | `en-US` | |
| Shazam region | `GB` | |

**Known limit:** Shazam answers with the release it knows best. Music that is re-released by others (Creative Commons tracks are often re-uploaded under new names) can come back under the wrong title and artist, which is why answers wait for review by default.

## Running it

```yaml
services:
  shazam:
    image: sonara-shazam-recognition   # docker build -t sonara-shazam-recognition shazam-recognition
    restart: unless-stopped
    environment:
      SONARA_MODULE_SECRET: ${SHAZAM_SECRET}   # openssl rand -base64 32, kept in .env
    networks: [sonara]
```

Then, in Sonara: **Administration → Modules → Add**, address `http://shazam:8080/manifest.json`, enter the same secret in **The module’s secret**, grant `recognition:audio` and enable it. Or install it from the official module directory and set the secret on its Connection tab. Without a shared secret the module refuses activation.

## Development

```bash
pip install -e ".[test]"   # or: uv run --with pytest --with ../path/to/Sonara-SDK/python python -m pytest
pytest
```

The tests replace Shazam with a recorded answer; nothing is sent to Shazam.

## License

MIT. ShazamIO and `shazamio_core` are MIT as well.
