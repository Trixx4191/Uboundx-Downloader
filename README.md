<div align="center">

<img src="https://img.shields.io/badge/UnboundX-Downloader-4A90D9?style=for-the-badge&logo=python&logoColor=white" alt="UnboundX Downloader"/>

**Download files from almost any kind of site: directory indexes, ordinary web pages, JavaScript apps, PeerTube and 1000+ video sites. Resumable and polite.**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://python.org)
[![License](https://img.shields.io/badge/License-MIT-22c55e?style=flat-square)](LICENSE)
[![Release](https://img.shields.io/github/v/release/Trixx4191/Uboundx-Downloader?style=flat-square&color=f59e0b)](https://github.com/Trixx4191/Uboundx-Downloader/releases)
[![Issues](https://img.shields.io/github/issues/Trixx4191/Uboundx-Downloader?style=flat-square)](https://github.com/Trixx4191/Uboundx-Downloader/issues)
[![Stars](https://img.shields.io/github/stars/Trixx4191/Uboundx-Downloader?style=flat-square&color=facc15)](https://github.com/Trixx4191/Uboundx-Downloader/stargazers)

[Features](#features) · [Quick Start](#quick-start) · [Usage](#usage) · [Configuration](#configuration-reference) · [Releases](https://github.com/Trixx4191/Uboundx-Downloader/releases)

</div>

---

## What is UnboundX Downloader?

UnboundX Downloader is a Python CLI and GUI tool that **detects what kind of site a URL points at** and picks the right way to download from it, keeping the remote folder structure where there is one and downloading only what's new.

Perfect for archiving conference talks, security slides, PDFs, and course videos from open directory indexes.

---

## Features

| | Feature |
|---|---|
| 🔁 | **Recursive crawling** — follows nested subdirectories automatically |
| 🗂️ | **Structure mirroring** — remote folder layout reproduced exactly |
| ⏭️ | **Smart resume** — skips existing files; safe to re-run |
| 📊 | **Live progress bar** — real-time `%` and MB/s per file |
| ⚙️ | **Dual config** — set defaults in `config.py`, override with CLI flags |
| 🐢 | **Polite delay** — configurable pause between requests |
| 🧹 | **Clean partials** — failed/incomplete files are auto-removed |
| 🖥️ | **GUI mode** — optional `gui.py` for a desktop interface |
| ▶️ | **PeerTube support** — downloads public videos from `/videos/browse` pages |
| 🧭 | **Auto-detects site type** — directory index, JSON listing, normal page, PeerTube or video site |
| 🌐 | **Any web page** — collects file links from `<a>`, `<video>`, `<source>`, `<img>`, `<iframe>` and scripts, with optional `--depth` crawling |
| ⚛️ | **JavaScript sites** — `--render` loads pages in headless Chromium (Playwright) |
| 🎬 | **Video sites** — anything [yt-dlp](https://github.com/yt-dlp/yt-dlp) supports |
| ⏯️ | **True resume** — interrupted downloads continue from a `.part` file using HTTP Range |

---

## Quick Start

```bash
# 1. Clone the repo
git clone https://github.com/Trixx4191/Uboundx-Downloader.git
cd Uboundx-Downloader

# 2. Install dependencies
pip install -r requirements.txt

# 3. Edit config.py to set your target URL, then run
python downloader.py
```

> **Requires Python 3.10+**

---

## Usage

### Option A — Edit `config.py`

Open `config.py` and set your target:

```python
BASE_URL   = "https://infocon.org/cons/DEF%20CON/DEF%20CON%2031/"
OUTPUT_DIR = "./downloads"
EXTENSIONS = ["mp4", "mkv", "pdf", "pptx", "ppt"]
DELAY_SEC  = 0.5
```

Then run:

```bash
python downloader.py
```

### Option B — CLI Flags

Override any config value at runtime:

| Flag | Description | Example |
|------|-------------|---------|
| `--url` | Base URL to crawl | `--url https://infocon.org/cons/DEF%20CON/` |
| `--out` | Output directory | `--out ./defcon` |
| `--ext` | File extensions | `--ext mp4 pdf` |
| `--delay` | Seconds between requests | `--delay 1.0` |
| `--timeout` | Download timeout in seconds | `--timeout 300` |
| `--mode` | `auto` (default), `listing`, `json`, `page`, `media`, `peertube` | `--mode page` |
| `--depth` | Page mode: levels of same-site links to follow | `--depth 2` |
| `--render` | Render pages with Playwright (JS-heavy sites) | `--render` |
| `--same-host` | Page mode: skip files hosted on other domains | `--same-host` |

Use `--ext "*"` to download every file type.

**Examples:**

```bash
# Download all DEF CON 31 videos
python downloader.py \
  --url "https://infocon.org/cons/DEF%20CON/DEF%20CON%2031/" \
  --out ./defcon31 \
  --ext mp4 mkv

# Slides only
python downloader.py \
  --url "https://infocon.org/skills/pwn.college%20-%20Hacking/Slides/" \
  --ext pdf pptx ppt

# With a polite delay
python downloader.py \
  --url "https://example.com/lectures/" \
  --delay 2.0
```

### Option C — GUI Mode

```bash
python gui.py
```

### PeerTube browse pages

Set `BASE_URL` to a public PeerTube browse page, or pass it with `--url`:

```bash
python downloader.py \
  --url "https://prozone.media/videos/browse" \
  --out ./downloads \
  --delay 1.0
```

The downloader uses the site's public API to enumerate videos and `yt-dlp` to save each video. Only content you are authorized to download should be saved. Login-only, private, or DRM-protected videos are not supported.

---

## Output Structure

The tool mirrors the remote folder layout exactly. For example, crawling:

```
https://infocon.org/skills/pwn.college - Hacking/Slides/04 Reverse Engineering/
```

Produces:

```
downloads/
└── 04 Reverse Engineering/
    ├── 01 - intro.mp4
    ├── 01 - intro.pdf
    ├── 02 - tools.mp4
    └── 02 - tools.pptx
```

---

## Configuration Reference

All defaults live in `config.py`. CLI flags override at runtime.

| Setting | Default | Description |
|---------|---------|-------------|
| `BASE_URL` | `https://prozone.media/videos/browse` | Any supported URL |
| `OUTPUT_DIR` | `./downloads` | Local root for saved files |
| `EXTENSIONS` | `mp4 mkv pdf pptx ppt` | File types to download |
| `DELAY_SEC` | `1.0` | Seconds between requests |
| `TIMEOUT_SEC` | `120` | Per-file download timeout |
| `MODE` | `auto` | Site type (see Compatibility) |
| `DEPTH` | `0` | Page mode link depth |
| `RENDER` | `False` | Use Playwright to render pages |

---

## Requirements

| Package | Version |
|---------|---------|
| Python | ≥ 3.10 |
| `requests` | ≥ 2.28 |
| `beautifulsoup4` | ≥ 4.12 |
| `yt-dlp` | ≥ 2025.1.26 |
| `curl_cffi` | ≥ 0.6 (optional, preferred HTTP client) |
| `playwright` | optional, for `--render` |

```bash
pip install -r requirements.txt
```

---

## Compatibility

With `--mode auto` (the default) the site type is detected:

| Site type | Examples | Mode |
|---|---|---|
| HTML directory index | Apache, nginx, lighttpd, LiteSpeed, Caddy, IIS, Python `http.server`, h5ai | `listing` (recursive) |
| JSON directory listing | nginx `autoindex_format json`, Caddy browse JSON | `json` (recursive) |
| Video site | YouTube, Vimeo, Dailymotion, SoundCloud, and other yt-dlp sites | `media` |
| PeerTube instance | `https://instance/videos/browse` | `peertube` |
| Any other page | blogs, course pages, conference sites, WordPress | `page` (falls back to yt-dlp for embedded players) |
| JavaScript-rendered app | React/Vue/Angular sites that load content after page load | add `--render` |

```bash
# Every PDF linked from a page and the pages it links to, two levels deep
python downloader.py --url "https://example.com/course/" --ext pdf --depth 2

# A JavaScript-heavy site
pip install playwright && playwright install chromium
python downloader.py --url "https://example.com/app/" --ext mp4 --render

# A video or playlist
python downloader.py --url "https://www.youtube.com/playlist?list=..." --out ./videos
```

Only download content you are allowed to. Login-only, private and DRM-protected content is not supported, and sites that block automated clients will return 403.

---

## Notes

- **Resume-safe** — re-running the script skips already-downloaded files and picks up new ones.
- **Partial downloads** — kept as `.part` files and resumed on the next run.
- **Stop anytime** — press `Ctrl+C` (or STOP in the GUI); re-run to continue.

---

## Contributing

Pull requests are welcome! For major changes, please open an issue first to discuss what you'd like to change.

1. Fork the repo
2. Create a branch: `git checkout -b feature/my-feature`
3. Commit your changes: `git commit -m 'Add my feature'`
4. Push: `git push origin feature/my-feature`
5. Open a Pull Request

---

## License

[MIT](LICENSE) © 2025 Trixx4191

---

<div align="center">
  <sub>If this tool saved you time, consider giving it a ⭐</sub>
</div>
