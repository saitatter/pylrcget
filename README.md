<p align="center">
  <img src="src/ui/assets/app-icon.svg" alt="PyLrcGet" width="120">
</p>

<h1 align="center">PyLrcGet</h1>

<p align="center">
  <strong>A native desktop lyrics manager and player for local music libraries.</strong><br>
  Browse, edit, sync, download, export, embed and publish synced or plain lyrics on Windows, macOS and Linux.
</p>

<p align="center">
  <a href="https://github.com/saitatter/pylrcget/actions/workflows/tests.yml"><img src="https://github.com/saitatter/pylrcget/actions/workflows/tests.yml/badge.svg?branch=main" alt="Tests"></a>
  <a href="https://github.com/saitatter/pylrcget/releases"><img src="https://img.shields.io/github/v/release/saitatter/pylrcget?label=release&color=7D1D57" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/platforms-Windows%20%7C%20macOS%20%7C%20Linux-2563eb" alt="Platforms">
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.13.15-3776AB?logo=python&logoColor=white" alt="Python 3.13.15"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-16a34a" alt="License: MIT"></a>
</p>

<p align="center">
  <a href="https://github.com/saitatter/pylrcget/releases/latest"><strong>Download Latest Release</strong></a> ·
  <a href="CHANGELOG.md">What's New</a> ·
  <a href="docs/README.md">Documentation</a>
</p>

<p align="center">
  <img src="docs/screenshots/tracks-dark.png" alt="PyLrcGet library, synced lyrics editor and player in the Dark theme" width="100%">
</p>

---

## Why PyLrcGet?

- **Your whole library in one place** - Scan local folders and browse by track, album, artist or album artist, with search and filters for synced, plain, missing and unsaved lyrics.
- **A real lyrics editor** - Edit synced (`.lrc`) and plain lyrics while the song plays, with validation, timing shifts and drafts kept apart from saved lyrics.
- **Downloads you control** - Fetch lyrics for one track or many from the providers you enable, in the order you choose.
- **Lyrics where your players need them** - Export `.lrc` / `.txt` sidecars, embed lyrics into audio files or publish them to LRCLIB.
- **Optional local AI sync** - Turn plain lyrics into timed drafts on your own machine, with CUDA when available and CPU fallback.
- **Your files stay yours** - Scanning never modifies audio files. The library is a local SQLite database.

---

## Inside the App

### Synced lyrics editor
Follow the current line during playback, snap or shift timestamps, add lines and check the result before saving. AI results stay as drafts until you save them.

<p align="center">
  <img src="docs/screenshots/lyrics-editor.png" alt="Synced lyrics editor with timestamps and the current line highlighted" width="720">
</p>

### Find missing lyrics
Tracks without lyrics are marked in the library. Download them, search manually, write your own or start an AI sync from the same panel.

![A track without lyrics and the actions available for it](docs/screenshots/missing-lyrics.png)

### Choose your providers
LRCLIB is enabled by default and Musixmatch is opt-in. Providers are tried from top to bottom, and a disabled provider is never used as a fallback. See [lyrics providers](docs/LYRICS_PROVIDERS.md).

<p align="center">
  <img src="docs/screenshots/settings-providers.png" alt="Download mode and lyrics provider order in Settings" width="560">
</p>

### Clean up safely
Clear plain lyrics, synced lyrics or drafts separately. Embedded lyrics and sidecar files are only removed when you ask for it.

<p align="center">
  <img src="docs/screenshots/clear-lyrics.png" alt="Clear Lyrics dialog with database, embedded and external file options" width="560">
</p>

### Make it yours
Pick one of 17 themes or follow the system, then adjust UI scale, font size, album art and keyboard shortcuts.

![PyLrcGet in the Light theme](docs/screenshots/tracks-light.png)

---

## Download & Install

Get the latest build from the **[Releases page](https://github.com/saitatter/pylrcget/releases/latest)**:

| Platform | Available packages |
|---|---|
| **Windows** (`x64`) | Installer, portable `.exe` and ZIP |
| **macOS** (`arm64`, Apple Silicon) | `.pkg` installer, portable build and `.tar.gz` |
| **Linux** (`x64`) | `.deb` package, portable build and `.tar.gz` |

Windows builds are currently unsigned, so SmartScreen may show a warning. On
first start, add your music folders and let PyLrcGet scan them.

## Supported audio formats

| Format | Scan | Lyrics read/write | Sidecar export |
|---|:---:|:---:|:---:|
| MP3, WAV | Yes | Yes | Yes |
| M4A / MP4 | Yes | Yes | Yes |
| FLAC, OGG / OGA, OPUS | Yes | Yes | Yes |
| WMA / ASF | Yes | Yes | Yes |
| DSF, DFF, MPC / Musepack | Yes | Yes | Yes |

Playback depends on the active backend and installed codecs. Metadata support
can be broader than playback support for a specific format.

## Help

- **No lyrics found:** check the enabled providers, their order and the track metadata.
- **AI packages missing:** open **Settings > AI Sync > Manage AI runtime**. See [AI Auto Sync](docs/AI_SYNC.md).
- **Playback issue:** check that the active backend and codecs support the file format.
- **Anything else:** open an [issue](https://github.com/saitatter/pylrcget/issues).

---

## Documentation

- [Lyrics providers](docs/LYRICS_PROVIDERS.md) and [Musixmatch notes](docs/MULTI_PROVIDER_MUSIXMATCH.md)
- [AI Auto Sync](docs/AI_SYNC.md) and its [validation report](docs/AI_VALIDATION.md)
- [Benchmark summary](benchmarks/RESULTS_SUMMARY.md)
- [Full documentation index](docs/README.md)

---

<details>
<summary><strong>For Developers & Contributors</strong></summary>

### Run from source

Development, tests and release builds use Python 3.13.15.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python --version  # must report Python 3.13.15
python -m pip install -e ".[dev]"
python main.py
```

### Verify

```powershell
$env:PYTHONPATH = "src"
$env:QT_QPA_PLATFORM = "offscreen"
python -m ruff check .
python -m pytest
```

Benchmark fixtures and output are generated under `benchmarks/`. Never point a
mutating benchmark at a real music folder; read-only source measurements must
use `--read-only-source`. See the [scanner and LRCLIB harness](tools/perf/README.md)
and the [AI sync harness](tools/ai_sync_bench/README.md).

### Build locally

```powershell
python -m pip install -r requirements.txt pyinstaller
pyinstaller --noconfirm pylrcget.spec
pyinstaller --noconfirm pylrcget-portable.spec  # portable single file
```

### Update the screenshots

```powershell
python tools/capture_screenshots.py
```

The tool runs the real application on a generated demo library and a temporary
database. It never opens your own library.

See [CONTRIBUTING.md](CONTRIBUTING.md), [AGENTS.md](AGENTS.md) and the
[release process](docs/release-notes.md).

</details>

---

PyLrcGet is an independent desktop reimplementation inspired by the LRCLIB
ecosystem, not a fork of the original LRCGET application. Licensed under
[MIT](LICENSE). Support the project on [Ko-fi](https://ko-fi.com/saitatter).
