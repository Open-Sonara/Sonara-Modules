# Spectrum

An official [Sonara](https://github.com/Open-Sonara/Sonara) module with two custom components, drawn in your theme's colors:

- **Neon bars** (`bars`): a mirrored waveform seek bar that glows in the accent color as the track plays. Sonara keeps its own accessible slider on top, so mouse, touch and keyboard work as usual.
- **Spectrum** (`spectrum`): frequency bars that move with the music, in Now Playing and the full-screen player.

It is a **static** module: there is no service to run. It needs only the `ui:custom_code` permission. Its files are listed with checksums in the release manifest; Sonara downloads them once, checks them and serves them in a sandbox without network access, so nothing leaves your browser. With reduced motion turned on, both components stay calm (no glow, no animation between updates).

It is also a small, readable example of custom components: [`assets/`](assets) holds the HTML, the CSS, a dependency-free bridge (`bridge.js`) and the two drawing scripts. See "Custom components" in [MODULES.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/MODULES.md#custom-components).

## Installing

1. In Sonara, open **Administration → Modules → Directory** and install **Spectrum** from the Sonara registry.
2. Grant `ui:custom_code` and enable it.
3. Choose the components in **Settings → Appearance** (seek bar: *Neon bars*; visualizer: *Spectrum*), or pick a theme that uses them.

Themes can use them too:

```json
"requires": [{ "type": "module", "id": "io.github.open-sonara.spectrum", "minimum_version": "1.0.0" }],
"components": {
  "seek_bar": { "style": "module", "component": "io.github.open-sonara.spectrum:bars", "fallback": "waveform" },
  "now_playing": { "visualizer": "io.github.open-sonara.spectrum:spectrum" }
}
```

## Releasing

`python scripts/build_registry.py --release spectrum` copies `assets/` to `releases/<version>/assets/` and lists every file with its SHA-256 in the release manifest. Releases are never edited afterwards, so bump `version` in `manifest.json` for any change.

## License

MIT.
