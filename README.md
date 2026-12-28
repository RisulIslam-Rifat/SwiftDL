# SwiftDL

**A free, fast, no-nonsense download manager — an original open-source
implementation of the classic download-manager feature set.**

SwiftDL speeds up any HTTP/HTTPS download with multiple parallel connections,
supports pause/resume/retry, and integrates with every major browser so files
grabbed in Chrome, Edge, Brave, Opera, Vivaldi or Firefox land in SwiftDL
automatically. It also downloads **BitTorrent** files (magnets and `.torrent`)
and **online videos** (YouTube and 1000+ sites, via yt-dlp) with a quality
picker.

**Repository layout**

```
├── src/            # application source (python -m swiftdl runs the GUI)
├── tests/          # engine test suite + end-to-end probes
├── build/          # icon generator + Windows build script
├── extension/      # browser extensions, ready to "Load unpacked"
│   ├── chromium/   #   Chrome / Edge / Brave / Opera / Vivaldi
│   └── firefox/    #   Firefox
├── swiftdl.spec    # PyInstaller build definition
└── README.md
```

```
Windows  ✓ release + CI (x64)        Linux   ✓ CI builds (x64 / arm64)
macOS    ✓ CI builds (Intel / ARM64)  Android (roadmap)
```

**Pre-built downloads:** every release on the
[Releases page](https://github.com/RisulIslam-Rifat/SwiftDL/releases)
ships binaries for Windows, Linux (x64 + arm64) and macOS (Intel + Apple
Silicon) — built automatically by GitHub Actions from this source and
verified with the built-in self test on each platform.

---

## Features

| Feature | Status |
|---|---|
| Multi-connection downloads (1–16 connections per file) | ✓ |
| Pause / resume / cancel / restart, even after app restart | ✓ |
| Automatic retry with backoff, connection-loss recovery | ✓ |
| Browser integration for **all** Chromium browsers + Firefox | ✓ |
| Right-click → “Download with SwiftDL” in the browser | ✓ |
| Works on **any site** serving files over HTTP/HTTPS | ✓ |
| **BitTorrent**: magnet links & .torrent files, DHT/trackers, pause/resume, seeding | ✓ |
| **Video downloads**: YouTube + 1000 sites (yt-dlp), quality/audio picker, ffmpeg merge | ✓ |
| Drag & drop links onto the window, multi-URL paste (Ctrl+N) | ✓ |
| Global speed limit, simultaneous-download limit | ✓ |
| Duplicate-name handling, server filename detection | ✓ |
| Cookie / referer forwarding from the browser | ✓ |
| System tray, completion notifications | ✓ |
| Single instance + local API (localhost, token-protected) | ✓ |
| Automatic fallback for servers without range support | ✓ |
| Built-in self test (`SwiftDL.exe --selftest`) | ✓ |
| Scheduling, site grabber | roadmap |

---

## Installing the Windows version

1. Copy `dist\SwiftDL.exe` anywhere (it is fully self-contained, no Python
   needed on the target PC).
2. Run it once. It creates its data folder in
   `%LOCALAPPDATA%\SwiftDL` (settings, download history, logs).
3. Enable browser integration: **⚙ Settings → Browser integration →
   Install / Repair**, then load the extension once per browser:

   * **Chrome / Edge / Brave / Opera / Vivaldi**
     1. Open `chrome://extensions` (or `edge://extensions`, …)
     2. Turn on **Developer mode**
     3. **Load unpacked** → pick either this repo's `extension/chromium`
        folder, or `%LOCALAPPDATA%\SwiftDL\extension\chromium` after
        running **Install / Repair** once
   * **Firefox**
     1. Open `about:debugging#/runtime/this-firefox`
     2. **Load Temporary Add-on…** → pick
        `extension/firefox/manifest.json` (repo) or
        `%LOCALAPPDATA%\SwiftDL\extension\firefox\manifest.json`

   From then on every download in the browser is handed to SwiftDL, and
   links can be grabbed with right-click → **Download with SwiftDL**.
   (Temporary add-ons must be re-loaded after each Firefox restart;
   publishing to the stores removes that limitation.)

---

## Torrents & videos

* **BitTorrent** — paste a magnet link or `.torrent` URL (or drop a local
  `.torrent` file) into **Add URL** (Ctrl+N); SwiftDL classifies it and runs
  it in its own libtorrent session with DHT, trackers and UPnP. Pause, resume,
  cancel and delete-with-file all work like normal downloads; finished
  torrents stop seeding automatically.
* **Video** — press **🎬 Video** and paste a page URL (YouTube, Vimeo,
  TikTok, Reddit, SoundCloud, …). SwiftDL reads the page with yt-dlp, shows
  every available format (progressive files, high-res video+audio merged with
  ffmpeg, or audio-only), then downloads it with full pause/resume. ffmpeg is
  auto-detected; without it only single-file formats are offered.

Both kinds of jobs appear in the same download list as HTTP downloads and are
also reachable through the local API (`/api/add`, `/api/media`,
`/api/media/probe`).

---

## Building from source

Requirements: Python 3.11+ (tested on 3.13), Windows/macOS/Linux.

```powershell
pip install PySide6 aiohttp platformdirs yt-dlp libtorrent pyinstaller pillow pytest
python -m pytest tests/test_engine.py -q     # engine test suite
python -m pytest tests/test_media.py -q      # torrent + video suites
python -m swiftdl --selftest                 # full self test
python -m swiftdl                            # run the GUI
build\build.ps1                              # Windows: build dist\SwiftDL.exe
```

Cross-platform builds use the same spec — Windows-only options (icon,
console) are enabled automatically per platform. CI does this for you on
every `v*` tag: see `.github/workflows/release.yml`.

---

## Architecture

```
src/swiftdl/
├── engine.py              # multi-segment download engine (own thread + asyncio loop)
├── db.py                  # SQLite persistence (resume state, history, media jobs)
├── torrent.py             # BitTorrent via libtorrent (own session + worker thread)
├── video.py               # video/audio via yt-dlp (probe + threaded downloads)
├── server.py              # localhost API (token-authenticated) for the browser host
├── native_host.py         # Chrome/Edge/Firefox native messaging host (--native-host)
├── install_integration.py # per-user registration (registry / JSON manifests)
├── selftest.py            # built-in verification (SwiftDL.exe --selftest)
├── ui/                    # PySide6 dark UI (main window, dialogs, theme)
└── integration/
    ├── extension_chromium/  # MV3 extension (pinned extension id via manifest "key")
    └── extension_firefox/   # MV3 variant (gecko id swiftdl@swiftdl.local)
```

**Download flow**

1. One probe request (`Range: bytes=0-16383`) learns the exact size, range
   support, ETag and real filename in a single round trip.
2. The file is split into N segments downloaded in parallel into one
   pre-allocated `.part` file at their own offsets.
3. Progress (per segment) is persisted every 2 s → pause, crash or reboot,
   then resume exactly where it stopped — validated by ETag/size when the
   server provides one.
4. Servers that lie about ranges (206 on probe, 200 later) or don't support
   ranges at all automatically fall back to a single connection.

**Browser flow**

```
browser download ─► extension (MV3) ─► native messaging ─► SwiftDL.exe --native-host
                                                              │ localhost API + token
                                                              ▼
                                                    SwiftDL engine starts the job
```

The extension probes the host *before* cancelling the browser's copy, and
hands the download back to the browser if SwiftDL can't take it — so nothing
is ever lost.

---

## Cross-platform roadmap

The core (engine, DB, API, native host) is pure Python + aiohttp and has no
Windows-specific code except registration, which is isolated in
`install_integration.py`:

| Platform | Plan |
|---|---|
| **Windows** | ✅ shipped — `dist\SwiftDL.exe` |
| **Linux** | Same codebase: PyInstaller build; native-host manifests are written to `~/.config/<browser>/NativeMessagingHosts/` (already implemented); `.desktop` file + distro packages |
| **macOS** | Same codebase: PyInstaller build; manifests to `~/Library/Application Support/<browser>/NativeMessagingHosts/` (already implemented); app bundle + code signing/notarization |
| **Android** | Separate lightweight Kotlin app sharing the same concepts (multi-connection HTTP, resumable `.part` files, `DownloadManager`-style UI) + a local server for “share to SwiftDL”; browser integration via Android's share sheet (extensions don't exist on Android) |

---

## Tests

* `tests/test_engine.py` — 14 tests against a local HTTP server covering
  multi-segment downloads, pause/resume, no-range servers, lying servers,
  unknown sizes, duplicates, cancellation, thread safety.
* `tests/test_media.py` — 8 tests for the media subsystems: URL routing,
  libtorrent error-code quirks, a full torrent roundtrip against a local
  seeder (file + magnet), pause/resume, the yt-dlp probe/download path and
  the `/api/media` endpoints.
* `python -m swiftdl --selftest` — the same checks packed into the EXE so any
  PC can verify the install offline, including a real torrent roundtrip with
  no internet (log: `%LOCALAPPDATA%\SwiftDL\selftest.log`).
* `tests/smoke_gui.py` — boots the real GUI and drives it over the API with a
  real internet download.

## Notes on originality

SwiftDL was written from scratch as original code. No part of any commercial
download manager is decompiled, copied or bundled; only the *feature concept*
(multi-connection downloading, pause/resume, browser integration) is shared —
techniques that have been part of public HTTP knowledge for decades. Browser
integration uses the documented Native Messaging APIs of each browser.

MIT licensed.
