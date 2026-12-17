<div align="center">

<img src="https://img.shields.io/badge/UnboundX-Downloader-4A90D9?style=for-the-badge&logo=python&logoColor=white" alt="UnboundX Downloader"/>

**Paste a link, see everything on it as thumbnails, pick what you want, download. Works with web pages, JavaScript sites, directory indexes, S3 buckets, sitemaps, RSS/podcast feeds, GitHub, GitLab, the Internet Archive, the Wayback Machine, PeerTube and 1000+ video and gallery sites.**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://python.org)
[![License](https://img.shields.io/badge/License-MIT-22c55e?style=flat-square)](LICENSE)
[![Release](https://img.shields.io/github/v/release/Trixx4191/Uboundx-Downloader?style=flat-square&color=f59e0b)](https://github.com/Trixx4191/Uboundx-Downloader/releases)
[![Issues](https://img.shields.io/github/issues/Trixx4191/Uboundx-Downloader?style=flat-square)](https://github.com/Trixx4191/Uboundx-Downloader/issues)
[![Stars](https://img.shields.io/github/stars/Trixx4191/Uboundx-Downloader?style=flat-square&color=facc15)](https://github.com/Trixx4191/Uboundx-Downloader/stargazers)

[Features](#features) · [Quick Start](#quick-start) · [Supported sites](#supported-sites) · [Command line](#command-line) · [Configuration](#configuration-reference) · [Releases](https://github.com/Trixx4191/Uboundx-Downloader/releases)

</div>

---

## What is UnboundX Downloader?

UnboundX works in two steps:

1. **Load**: it works out what kind of site the link points at and lists every file it can find there, without downloading anything.
2. **Download**: you pick from a thumbnail grid (or press *Select all*) and it saves the chosen files, keeping the site's folder structure.

---

## Features

| | Feature |
|---|---|
| 🖼️ | **Thumbnail picker**: everything found appears as a card with a preview, type, size and source |
| ✅ | **Select all / none / invert**, shift-click ranges, right-click "select all of this type" |
| 🧭 | **Auto-detects the site type** (see [Supported sites](#supported-sites)) |
| 🔎 | **Finds hidden media**: lazy-loaded and blurred placeholders, `srcset`, CSS backgrounds, `<noscript>`, JSON in scripts, Open Graph tags |
| 🧩 | **Unwraps image wrappers** to the full-size original: Next.js `/_next/image`, Cloudflare `/cdn-cgi/image`, Nuxt `/_ipx`, MediaWiki thumbs, WordPress/Shopify resized copies, CDN `?w=` resize parameters |
| ⚛️ | **Render JavaScript**: loads the page in headless Chromium, scrolls it to trigger lazy loading, and records every image/video/audio the page actually loads |
| ⚡ | **Parallel downloads**: several files at once (videos included), and large files split across several connections, with idle connections taking over unfinished pieces (like IDM/aria2) |
| ⏯️ | **Resumable**: stop any time; single and multi-connection downloads continue where they left off |
| 📈 | **Live speed and time remaining** in the app and the terminal |
| 🗂️ | **Keeps folder structure**, skips files you already have |
| 📝 | **Save page text**: pull the readable text of articles and essays (web pages, not files) to .txt, .md or .html |
| 🖥️ | **GUI and CLI** share the same engine |

---

## Quick Start

```bash
git clone https://github.com/Trixx4191/Uboundx-Downloader.git
cd Uboundx-Downloader
python install.py      # installs every dependency + the browser used for JavaScript pages

python gui.py          # desktop app
```

> **Requires Python 3.10+.** `install.py` runs `pip install -r requirements.txt` and `playwright install chromium` for you (add `--no-browser` to skip the ~170 MB browser download). If your system blocks pip outside a virtual environment, create one first: `python -m venv .venv` and activate it.

### Using the app

1. Paste a link and press **Load** (or Enter).
2. Narrow the grid with the type chips (*Images*, *Videos*, *Documents*, …) or the **Filter** box.
3. Click cards to select them, or press **Select all**. Double-click opens a file in your browser; right-click for more.
4. Choose **Save to** and press **Download**. Cards show progress and turn green when saved.

If a page shows nothing, tick **Render JavaScript** (the app also tries this automatically when the plain HTML has no files), or set **Follow links** to 1–2 levels.

---

## Supported sites

With *Site type: auto* the right method is picked from the link:

| Link | What gets listed | Site type |
|---|---|---|
| Any web page | Every image, video, audio, document and archive the page references; embedded YouTube/Vimeo players | `page` |
| JavaScript-built pages (React, Vue, infinite scroll) | Everything the rendered page loads | `page` + Render JavaScript |
| `github.com/user` | Every public repository as a zip | `github` |
| `github.com/user/repo` | Source zip, all release assets, every file in the repo | `github` |
| `github.com/user/repo/tree/branch/folder`, `/blob/...`, `/releases` | That folder, file or the releases | `github` |
| `gitlab.com/group/project` (and self-hosted GitLab) | Source zip, release assets, every file; `/-/tree/`, `/-/blob/`, `/-/releases` too | `gitlab` |
| `archive.org/details/<item>` | Every file in the item (originals and derived copies) | `archive` |
| `archive.org/details/<collection>` | Every item in the collection as a zip | `archive` |
| `web.archive.org/web/<date>/<site>/` | Every file the Wayback Machine captured under that address | `wayback` |
| `web.archive.org/web/<date>/<page>` | The archived page and every file it references | `wayback` |
| Apache, nginx, lighttpd, Caddy, IIS, Python `http.server`, h5ai indexes | Every file, recursively | `listing` |
| nginx `autoindex_format json`, Caddy JSON | Every file, recursively | `json` |
| S3-style buckets (AWS S3, DigitalOcean Spaces, Cloudflare R2, MinIO, GCS XML) | Every object in the bucket (follows pagination) | `s3` |
| `sitemap.xml` / sitemap index (gzip ok) | Every file it lists, plus every page as text when *Save page text* is on | `sitemap` |
| RSS / Atom feeds | Enclosures and media — podcasts, blog images/video | `feed` |
| YouTube, Vimeo, SoundCloud, Twitch, Dailymotion, … (playlists and channels too) | Every video/track, via [yt-dlp](https://github.com/yt-dlp/yt-dlp) | `media` |
| Instagram, Reddit, DeviantArt, Pixiv, Imgur, Wikimedia, … | Every image, via [gallery-dl](https://github.com/mikf/gallery-dl) if installed | `gallery` |
| PeerTube instances (`/videos/browse`) | Every public video | `peertube` |

Set `GITHUB_TOKEN` in your environment to lift GitHub's limit of 60 API requests per hour.

### About blurred and hidden images

Many sites show a blurred or tiny placeholder first and load the real image with JavaScript, or serve images through a resizing proxy. UnboundX reads the lazy-load attributes, picks the largest `srcset` candidate, unwraps proxy URLs, and with *Render JavaScript* records the images the browser actually downloads, so you get the full-size file. If the larger original doesn't exist, it falls back to the copy the page showed.

It does **not** get around logins, paywalls or DRM. If a site only sends a blurred image to visitors who haven't paid or signed in, the full image never reaches your computer, so no tool can download it. Only download content you have the right to.

---

## Command line

```bash
python downloader.py --url URL [options]
```

| Flag | Description |
|------|-------------|
| `--url`, `-u` | Link to download from |
| `--out`, `-o` | Output folder (default `./downloads`) |
| `--list` | Only list what was found (`*` marks what the filter would download) |
| `--type image video …` | Only these kinds: `image video audio document archive code page other` |
| `--ext pdf mp4 …` | Only these extensions (`"*"` = everything) |
| `--mode` | `auto` (default), `page`, `listing`, `json`, `github`, `archive`, `wayback`, `gallery`, `media`, `peertube` |
| `--depth N` | Page mode: follow same-site links N levels deep |
| `--render` | Render pages in headless Chromium |
| `--no-auto-render` | Don't retry with rendering when the plain HTML has no files |
| `--same-host` | Page mode: skip files hosted on other domains |
| `--assets` | Page mode: also list scripts, stylesheets and fonts |
| `--pages [text\|md\|html]` | Page mode: save each page's readable text (default `text`) |
| `--follow-host` | Page mode: follow links anywhere on the same site, not just under the start URL |
| `--link-contains TEXT` | Page mode: only follow links whose URL contains TEXT |
| `--workers N`, `-j N` | Files downloaded at the same time (default 4) |
| `--connections N`, `-c N` | Connections per large file (default 4; `1` turns splitting off) |
| `--max N` | Stop listing after N items (default 5000) |
| `--delay`, `--timeout` | Politeness delay and timeout in seconds |

```bash
# See what's on a page first
python downloader.py --url "https://example.com/gallery" --list

# Every image from a JavaScript-heavy page
python downloader.py --url "https://example.com/gallery" --type image --render

# All PDFs from a course site, following links two levels deep
python downloader.py --url "https://example.com/course/" --ext pdf --depth 2

# Release assets of a GitHub or GitLab project
python downloader.py --url "https://github.com/owner/repo/releases" --type archive

# Every object in an open S3 bucket
python downloader.py --url "https://data.example.com/" --mode s3

# A whole podcast feed
python downloader.py --url "https://example.com/podcast.rss" --type audio

# Archive a whole site's text from its sitemap
python downloader.py --url "https://example.com/sitemap.xml" --pages text

# Everything the Wayback Machine has under an old site
python downloader.py --url "https://web.archive.org/web/2008/http://example.com/files/"

# A playlist
python downloader.py --url "https://www.youtube.com/playlist?list=..." --out ./videos

# Save the text of an open college-essay collection (just the essays, no images)
python downloader.py --url "https://apply.jhu.edu/application-process/essays-that-worked/" \
  --pages text --type page --depth 1 --follow-host --link-contains hopkins-insider
```

### Saving page text

`--pages` (or **Save page text** in the app) saves the readable words of a page — article and
essay bodies with the navigation, headers and footers stripped — as `.txt`, `.md` or `.html`,
instead of only its files. Combine it with `--depth`, `--follow-host` and `--link-contains` to
walk a hub page and save every linked article. In the app, add `--type page`'s equivalent by
picking the **Pages** chip to hide the images and videos.

Press `Ctrl+C` to stop. Partial files are kept as `.part` (plus `.part.json` for multi-connection downloads) and resume on the next run.

### How parallel downloading works

- Up to `--workers` items download at the same time, biggest first, from one shared queue (direct files and yt-dlp videos alike).
- A file of 8 MB or more on a server that supports HTTP Range is split into `--connections` pieces fetched at once. When a connection finishes early it takes over half of the largest piece still running, so every connection stays busy until the end.
- Video sites use yt-dlp's own parallel fragment download with the same connection count.
- Each thread has its own HTTP session. Servers that refuse ranges get one connection per file.
- Splitting helps most when a server limits speed per connection. If your own connection is the limit, extra connections add little.

---

## Output Structure

Files keep the folder structure of their source:

```
downloads/
├── cons/DEF CON 31/slides/talk.pdf          # directory index
├── repo/docs/diagram.png                    # GitHub
├── night_of_the_living_dead_dvd/Night.mp4   # archive.org
├── www.example.com/files/old.zip            # Wayback Machine
├── Youtube/Some Video [dQw4w9WgXcQ].mp4     # yt-dlp
└── _external/cdn.example.net/img/photo.jpg  # files a page loads from other domains
```

---

## Configuration Reference

Defaults live in `config.py`; CLI flags and the GUI override them.

| Setting | Default | Description |
|---------|---------|-------------|
| `BASE_URL` | | Link pre-filled in the app / used by the CLI |
| `OUTPUT_DIR` | `./downloads` | Where files are saved |
| `EXTENSIONS` | `["*"]` | CLI filter (`"*"` = everything) |
| `MODE` | `auto` | Site type |
| `DEPTH` | `0` | Link levels to follow on ordinary pages |
| `RENDER` | `False` | Render pages with JavaScript |
| `WORKERS` | `4` | Files downloaded at the same time |
| `CONNECTIONS` | `4` | Connections per large file (files over 8 MB on servers that allow it) |
| `MAX_ITEMS` | `5000` | Most items one Load lists |
| `SAVE_PAGES` | `""` | Save page text: `""`, `text`, `md` or `html` |
| `DELAY_SEC` | `0.5` | Pause between requests |
| `TIMEOUT_SEC` | `120` | Per-request timeout |
| `GITHUB_TOKEN` | `""` | Optional GitHub API token; prefer the environment variable |
| `GITLAB_TOKEN` | `""` | Optional GitLab token for private/self-hosted projects |
| `HEADERS` | Chrome-like | HTTP headers sent with every request |

---

## Requirements

Everything is in `requirements.txt`; `python install.py` installs it all.

| Package | Needed for |
|---------|------------|
| Python ≥ 3.10 | everything |
| `requests`, `beautifulsoup4`, `brotli` | core |
| `curl_cffi` | browser-like HTTP client (falls back to `requests`) |
| `yt-dlp[default]` | video and audio sites |
| `gallery-dl` | gallery and social sites |
| `imageio-ffmpeg` | bundled ffmpeg for merging best-quality video and audio |
| `pillow` | thumbnails in the app |
| `playwright` + its Chromium | Render JavaScript (falls back to an installed Chrome/Chromium) |

```bash
python install.py               # or: pip install -r requirements.txt && python -m playwright install chromium
```

---

## Notes

- **Resume-safe**: already-downloaded files are skipped; interrupted ones continue from `.part`.
- **Polite**: a configurable delay between requests and a cap on parallel downloads.
- **Blocked sites**: sites that refuse automated clients return HTTP 403, and UnboundX reports that instead of trying to get around it.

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
