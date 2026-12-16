"""
UnboundX download engine.

Shared by the CLI (downloader.py) and the GUI (gui.py). It works out what kind
of site a URL points at and picks a strategy for it:

  peertube  PeerTube instance: list videos through the public API, save with yt-dlp
  media     A page yt-dlp has a dedicated extractor for (YouTube, Vimeo, ...)
  json      JSON directory listings (nginx autoindex_format json, Caddy browse)
  listing   HTML directory indexes: Apache, nginx, lighttpd, Caddy, IIS,
            Python http.server, h5ai, and similar "file browser" pages
  page      Any other HTML page: collect matching file links (and optionally
            follow same-site links up to --depth levels)

JavaScript-rendered pages can be loaded through Playwright (--render) when it
is installed. Progress is reported through a callback as plain dict events,
so any front end can display it.
"""

import json
import os
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass, field

from bs4 import BeautifulSoup

try:
    import config as cfg
except ImportError:
    cfg = None


def resolve_cfg(attr, fallback):
    return getattr(cfg, attr, fallback) if cfg else fallback


DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

MODES = ("auto", "listing", "json", "page", "media", "peertube")

# Extensions that are web pages, not downloadable files, when --ext is "*".
PAGE_EXTENSIONS = {
    "", "html", "htm", "xhtml", "php", "asp", "aspx", "jsp", "cgi", "shtml", "cfm",
}

LISTING_MARKERS = (
    "index of /",            # Apache, nginx, lighttpd, LiteSpeed
    "directory listing for",  # Python http.server
    "[to parent directory]",  # IIS
    "parent directory",       # Apache fancy index
    "_h5ai",                  # h5ai
    "caddy",                  # Caddy file_server browse
    "directory listing",      # misc
    "file browser",
)

ALL_EXTENSIONS = {"*", "all", "any"}


def make_session(headers=None):
    """Return (session, backend_name). Prefers curl_cffi, falls back to requests."""
    try:
        from curl_cffi import requests as curl_requests
        session = curl_requests.Session(impersonate="chrome120")
        backend = "curl_cffi (chrome120 TLS)"
    except ImportError:
        import requests
        session = requests.Session()
        backend = "requests"
    session.headers.update(headers or resolve_cfg("HEADERS", DEFAULT_HEADERS))
    return session, backend


@dataclass
class Options:
    url: str
    output_dir: str = "./downloads"
    extensions: list = field(default_factory=lambda: ["mp4", "mkv", "pdf", "pptx", "ppt"])
    delay: float = 1.0
    timeout: int = 120
    mode: str = "auto"
    depth: int = 0            # page mode: how many link levels to follow (0 = start page only)
    render: bool = False      # load pages through Playwright
    chunk_size: int = 512 * 1024
    same_host_files: bool = False  # only download files hosted on the start URL's host


class Engine:
    def __init__(self, opts, session=None, log=None, stop_event=None):
        self.opts = opts
        if session is None:
            session, self.backend = make_session()
        else:
            self.backend = type(session).__module__.split(".")[0]
        self.session = session
        self.emit = log or (lambda event: None)
        self.stop = stop_event or threading.Event()
        self.exts = [e.lower().lstrip(".") for e in opts.extensions]
        self.any_ext = any(e in ALL_EXTENSIONS for e in self.exts)
        self.start_url = opts.url.strip()
        self.base_url = self.start_url
        self.file_root = None   # files are mirrored relative to this URL (defaults to base_url)
        self.visited = set()
        self.downloaded = set()
        self.stats = {"downloaded": 0, "skipped": 0, "failed": 0, "bytes": 0}
        self._browser = None
        self._playwright = None
        self._prefetched = {}

    # ------------------------------------------------------------------ events
    def log(self, text, level="info"):
        self.emit({"status": "log", "level": level, "text": text})

    def _stats(self):
        self.emit({"status": "stats", **self.stats})

    # ------------------------------------------------------------------ entry
    def run(self):
        try:
            mode = self.opts.mode
            if mode == "auto":
                mode = self.detect_mode()
            self.log(f"Mode: {mode}", "info")
            if mode == "peertube":
                self.run_peertube()
            elif mode == "media":
                self.run_media([self.start_url])
            elif mode == "json":
                self.base_url = _dir_url(self.start_url)
                self.crawl_json(self.base_url)
            elif mode == "listing":
                self.base_url = _dir_url(self.start_url)
                self.crawl_listing(self.base_url)
            else:
                self.base_url = self.start_url.split("?", 1)[0].rsplit("/", 1)[0] + "/"
                parsed = urllib.parse.urlparse(self.start_url)
                self.file_root = f"{parsed.scheme}://{parsed.netloc}/"
                self.crawl_page(self.start_url, self.opts.depth)
                if self.stats["downloaded"] + self.stats["skipped"] == 0 and not self.stop.is_set():
                    self.log("No matching file links on the page; trying yt-dlp for embedded media.", "warn")
                    self.run_media([self.start_url], quiet_fail=True)
        finally:
            self._close_browser()
        return self.stats

    def detect_mode(self):
        url = self.start_url
        path = urllib.parse.urlparse(url).path.rstrip("/")
        if path == "/videos/browse":
            return "peertube"
        if _ytdlp_has_extractor(url):
            return "media"
        page = self.fetch(url)
        if page is None:
            return "page"
        self._prefetched[url] = page
        if page.is_json and _parse_json_listing(page.text) is not None:
            return "json"
        lower = page.text.lower()
        if _looks_like_peertube(lower) and path in PEERTUBE_INDEX_PATHS:
            return "peertube"
        if looks_like_listing(page.text, page.url):
            return "listing"
        return "page"

    # ------------------------------------------------------------------ fetching
    def fetch(self, url, accept_json=False):
        """GET a page with retries. Returns a Page or None."""
        if not accept_json and url in self._prefetched:
            return self._prefetched.pop(url)
        if self.opts.render and not accept_json:
            return self._fetch_rendered(url)
        headers = {"Accept": "application/json"} if accept_json else None
        for attempt in range(1, 4):
            if self.stop.is_set():
                return None
            try:
                r = self.session.get(url, timeout=30, headers=headers)
                r.raise_for_status()
                ctype = r.headers.get("content-type", "").lower()
                return Page(url=str(r.url), text=r.text, is_json="json" in ctype)
            except Exception as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status in (401, 403, 404, 410):
                    hint = {401: "login required", 403: "access denied", 404: "not found", 410: "gone"}[status]
                    self.log(f"HTTP {status} ({hint}): {url}", "error")
                    return None
                if attempt == 3:
                    self.log(f"Giving up on {url}: {exc}", "error")
                    return None
                wait = attempt * 3
                self.log(f"Attempt {attempt}/3 failed for {url}: {exc}. Retrying in {wait}s", "warn")
                time.sleep(wait)
        return None

    def _fetch_rendered(self, url):
        try:
            if self._browser is None:
                from playwright.sync_api import sync_playwright
                self._playwright = sync_playwright().start()
                self._browser = self._playwright.chromium.launch(headless=True)
            page = self._browser.new_page(user_agent=self.session.headers.get("User-Agent"))
            media = []

            def on_response(resp):
                ctype = resp.headers.get("content-type", "")
                if ctype.startswith(("video/", "audio/")) or "mpegurl" in ctype:
                    media.append(resp.url)

            page.on("response", on_response)
            page.goto(url, wait_until="networkidle", timeout=self.opts.timeout * 1000)
            html = page.content()
            final = page.url
            page.close()
            extra = "".join(f'<a href="{m}"></a>' for m in media)
            return Page(url=final, text=html + extra, is_json=False)
        except ImportError:
            self.log("--render needs Playwright: pip install playwright && playwright install chromium", "error")
            self.opts.render = False
            return self.fetch(url)
        except Exception as exc:
            self.log(f"Render failed for {url}: {exc}", "error")
            return None

    def _close_browser(self):
        try:
            if self._browser:
                self._browser.close()
            if self._playwright:
                self._playwright.stop()
        except Exception:
            pass
        self._browser = self._playwright = None

    # ------------------------------------------------------------------ strategies
    def crawl_listing(self, url):
        """Recursive crawl of an HTML directory index, staying under base_url."""
        if self.stop.is_set() or url in self.visited:
            return
        self.visited.add(url)
        self.emit({"status": "scan", "url": url})
        page = self.fetch(url)
        if page is None:
            return
        if page.is_json:
            return self._walk_json(page)
        found = 0
        subdirs = []
        for link in extract_links(page.text, page.url, tags=("a",)):
            if self.stop.is_set():
                return
            if self.is_target(link):
                self.download(link)
                found += 1
            elif link.endswith("/") and self.under_base(link) and link not in self.visited:
                subdirs.append(link)
        for sub in subdirs:
            self.crawl_listing(sub)
        if found == 0:
            self.log(f"No matching files in {url}", "dim")

    def crawl_json(self, url):
        if self.stop.is_set() or url in self.visited:
            return
        self.visited.add(url)
        self.emit({"status": "scan", "url": url})
        page = self.fetch(url, accept_json=True)
        if page is not None:
            self._walk_json(page)

    def _walk_json(self, page):
        entries = _parse_json_listing(page.text)
        if entries is None:
            self.log(f"Not a JSON listing: {page.url}", "warn")
            return
        dir_url = _dir_url(page.url)
        for name, is_dir in entries:
            if self.stop.is_set():
                return
            link = urllib.parse.urljoin(dir_url, urllib.parse.quote(name.strip("/")) + ("/" if is_dir else ""))
            if is_dir:
                if self.under_base(link):
                    self.crawl_json(link)
            elif self.is_target(link):
                self.download(link)

    def crawl_page(self, url, depth):
        """Collect file links from any HTML page, following same-site links to `depth`."""
        if self.stop.is_set() or url in self.visited:
            return
        self.visited.add(url)
        self.emit({"status": "scan", "url": url})
        page = self.fetch(url)
        if page is None:
            return
        start_host = urllib.parse.urlparse(self.start_url).netloc
        to_follow = []
        for link in extract_links(page.text, page.url):
            if self.stop.is_set():
                return
            if self.is_target(link):
                if self.opts.same_host_files and urllib.parse.urlparse(link).netloc != start_host:
                    continue
                self.download(link)
            elif depth > 0 and _is_html_like(link) and self.under_base(link):
                to_follow.append(link)
        for link in to_follow:
            self.crawl_page(link, depth - 1)

    def run_peertube(self):
        from peertube import list_video_urls
        parsed = urllib.parse.urlparse(self.start_url)
        root = f"{parsed.scheme}://{parsed.netloc}/videos/browse"
        self.run_media(list_video_urls(root, self.session, self.opts.timeout),
                       template=os.path.join("%(uploader)s", "%(title)s [%(id)s].%(ext)s"))

    def run_media(self, urls, quiet_fail=False, template=None):
        try:
            from yt_dlp import YoutubeDL
        except ImportError:
            self.log("yt-dlp is not installed: pip install yt-dlp", "error")
            return
        out = self.opts.output_dir
        os.makedirs(out, exist_ok=True)
        template = template or os.path.join(
            "%(extractor_key)s", "%(playlist_title|)s", "%(title).150B [%(id)s].%(ext)s")

        def hook(data):
            if self.stop.is_set():
                raise KeyboardInterrupt("stopped")
            if data.get("status") == "downloading":
                self.emit({"status": "progress",
                           "name": os.path.basename(data.get("filename", "")),
                           "done": data.get("downloaded_bytes", 0) or 0,
                           "total": data.get("total_bytes") or data.get("total_bytes_estimate") or 0})
            elif data.get("status") == "finished":
                self.stats["downloaded"] += 1
                self.stats["bytes"] += data.get("total_bytes", 0) or 0
                self._stats()
                self.emit({"status": "file_done", "name": os.path.basename(data.get("filename", ""))})

        ydl_opts = {
            "outtmpl": os.path.join(out, template),
            "format": "bv*+ba/b",
            "merge_output_format": "mp4",
            "continuedl": True,
            "overwrites": False,
            "retries": 3,
            "socket_timeout": self.opts.timeout,
            "sleep_interval": self.opts.delay,
            "quiet": True,
            "no_warnings": True,
            "ignoreerrors": False,
            "progress_hooks": [hook],
            "logger": _YtdlpLogger(self),
            "http_headers": {"User-Agent": self.session.headers.get("User-Agent", DEFAULT_HEADERS["User-Agent"])},
        }
        with YoutubeDL(ydl_opts) as ydl:
            for url in urls:
                if self.stop.is_set():
                    return
                self.emit({"status": "video", "url": url})
                try:
                    ydl.download([url])
                except KeyboardInterrupt:
                    return
                except Exception as exc:
                    if quiet_fail:
                        self.log(f"yt-dlp found nothing to download: {_short(exc)}", "dim")
                    else:
                        self.stats["failed"] += 1
                        self._stats()
                        self.emit({"status": "fail", "url": url, "error": _short(exc)})
                time.sleep(self.opts.delay)

    # ------------------------------------------------------------------ helpers
    def is_target(self, link):
        path = urllib.parse.urlparse(link).path
        name = urllib.parse.unquote(path.rsplit("/", 1)[-1]).lower()
        if not name or path.endswith("/"):
            return False
        ext = name.rsplit(".", 1)[-1] if "." in name else ""
        if self.any_ext:
            return ext not in PAGE_EXTENSIONS
        return ext in self.exts

    def under_base(self, link):
        b = urllib.parse.urlparse(self.base_url)
        u = urllib.parse.urlparse(link)
        if u.netloc != b.netloc:
            return False
        return urllib.parse.unquote(u.path).startswith(urllib.parse.unquote(b.path))

    def local_path(self, url):
        b = urllib.parse.urlparse(self.file_root or self.base_url)
        u = urllib.parse.urlparse(url)
        path = urllib.parse.unquote(u.path)
        base_path = urllib.parse.unquote(b.path)
        if u.netloc == b.netloc and path.startswith(base_path):
            rel = path[len(base_path):]
        else:
            rel = f"_external/{u.netloc}{path}"
        parts = [_safe_name(p) for p in rel.split("/") if p and p not in (".", "..")]
        if not parts:
            parts = ["index"]
        return os.path.join(self.opts.output_dir, *parts)

    def download(self, url):
        if url in self.downloaded:
            return
        self.downloaded.add(url)
        local = self.local_path(url)
        name = os.path.basename(local)
        if os.path.exists(local):
            self.stats["skipped"] += 1
            self._stats()
            self.emit({"status": "skip", "name": name})
            return
        os.makedirs(os.path.dirname(local), exist_ok=True)
        part = local + ".part"
        self.emit({"status": "file_start", "name": name, "url": url})

        for attempt in range(1, 4):
            if self.stop.is_set():
                return
            try:
                have = os.path.getsize(part) if os.path.exists(part) else 0
                headers = {"Range": f"bytes={have}-"} if have else None
                r = self.session.get(url, stream=True, timeout=self.opts.timeout, headers=headers)
                if r.status_code == 416:  # already complete
                    os.replace(part, local)
                    break
                r.raise_for_status()
                if have and r.status_code != 206:
                    have = 0  # server ignored Range; start over
                total = int(r.headers.get("content-length", 0) or 0) + have
                done = have
                with open(part, "ab" if have else "wb") as fh:
                    for chunk in r.iter_content(chunk_size=self.opts.chunk_size):
                        if self.stop.is_set():
                            return  # keep .part for resume
                        if chunk:
                            fh.write(chunk)
                            done += len(chunk)
                            self.emit({"status": "progress", "name": name, "done": done, "total": total})
                os.replace(part, local)
                self.stats["downloaded"] += 1
                self.stats["bytes"] += done - have
                self._stats()
                self.emit({"status": "file_done", "name": name, "bytes": done})
                time.sleep(self.opts.delay)
                return
            except Exception as exc:
                self.log(f"{name}: attempt {attempt}/3 failed: {_short(exc)}", "warn")
                if attempt < 3:
                    time.sleep(attempt * 3)
        else:
            self.stats["failed"] += 1
            self._stats()
            self.emit({"status": "fail", "url": url, "error": "download failed after 3 attempts"})


# ---------------------------------------------------------------------- utilities

class _YtdlpLogger:
    """Send yt-dlp's own messages through the engine instead of stderr."""

    def __init__(self, engine):
        self.engine = engine

    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        pass

    def error(self, msg):
        self.engine.log(msg.replace("ERROR: ", "yt-dlp: ", 1)[:300], "dim")


@dataclass
class Page:
    url: str
    text: str
    is_json: bool


PEERTUBE_INDEX_PATHS = {"", "/videos/browse", "/videos/local", "/videos/trending",
                        "/videos/recently-added", "/videos/overview"}

LINK_ATTRS = {
    "a": ("href",), "area": ("href",), "link": ("href",),
    "img": ("src", "data-src"), "source": ("src", "srcset"), "video": ("src", "poster"),
    "audio": ("src",), "track": ("src",), "embed": ("src",), "object": ("data",),
    "iframe": ("src",),
}

_URL_IN_TEXT = re.compile(
    r"""["'(](https?://[^"'()\s<>]+?|/[^"'()\s<>]+?)["')]""", re.IGNORECASE)


def extract_links(html, page_url, tags=None):
    """Return absolute, de-duplicated URLs found in the page, in document order."""
    soup = BeautifulSoup(html, "html.parser")
    base = soup.find("base", href=True)
    base_url = urllib.parse.urljoin(page_url, base["href"]) if base else page_url
    seen, out = set(), []

    def add(raw):
        raw = (raw or "").strip()
        if not raw or raw.startswith(("#", "javascript:", "mailto:", "data:", "tel:", "?")):
            return
        url = urllib.parse.urljoin(base_url, raw).split("#", 1)[0]
        if url.startswith(("http://", "https://")) and url not in seen:
            seen.add(url)
            out.append(url)

    for tag, attrs in LINK_ATTRS.items():
        if tags and tag not in tags:
            continue
        for el in soup.find_all(tag):
            for attr in attrs:
                value = el.get(attr)
                if not value:
                    continue
                if attr == "srcset":
                    for candidate in value.split(","):
                        add(candidate.strip().split(" ")[0])
                else:
                    add(value)
            # data-href / data-url / data-file style attributes
            for attr, value in el.attrs.items():
                if attr.startswith("data-") and isinstance(value, str) and ("/" in value or "." in value):
                    if attr in ("data-href", "data-url", "data-file", "data-download", "data-video"):
                        add(value)
    if not tags:
        for script in soup.find_all("script"):
            for match in _URL_IN_TEXT.finditer(script.string or ""):
                add(match.group(1))
    return out


def looks_like_listing(html, url):
    lower = html.lower()
    soup = BeautifulSoup(html, "html.parser")
    title = (soup.title.string or "").lower() if soup.title and soup.title.string else ""
    h1 = soup.find("h1")
    heading = h1.get_text(" ", strip=True).lower() if h1 else ""
    for marker in LISTING_MARKERS[:3]:
        if marker in title or marker in heading:
            return True
    if "[to parent directory]" in lower or "_h5ai" in lower:
        return True
    if '<meta name="generator" content="caddy' in lower or "caddy" in title:
        return True
    # Structural guess: most anchors are plain children of this directory.
    path = urllib.parse.unquote(urllib.parse.urlparse(url).path)
    path = path if path.endswith("/") else path.rsplit("/", 1)[0] + "/"
    anchors = [a["href"] for a in soup.find_all("a", href=True)]
    if len(anchors) < 2:
        return False
    children = 0
    for href in anchors:
        target = urllib.parse.unquote(urllib.parse.urlparse(urllib.parse.urljoin(url, href)).path)
        rest = target[len(path):] if target.startswith(path) else None
        if rest and "/" not in rest.rstrip("/"):
            children += 1
    has_parent = any(h in ("../", "..") or "parent directory" in lower for h in anchors)
    return has_parent and children / len(anchors) >= 0.6


def _parse_json_listing(text):
    """Parse nginx/Caddy-style JSON listings into [(name, is_dir)], or None."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    if isinstance(data, dict):
        for key in ("files", "items", "entries", "data", "children"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if not isinstance(data, list):
        return None
    entries = []
    for item in data:
        if not isinstance(item, dict):
            return None
        name = item.get("name") or item.get("filename") or item.get("path")
        if not name:
            continue
        kind = str(item.get("type", "")).lower()
        is_dir = (kind in ("directory", "dir", "folder") or item.get("is_dir") is True
                  or item.get("isDir") is True or str(name).endswith("/"))
        entries.append((str(name), bool(is_dir)))
    return entries


def _looks_like_peertube(lower_html):
    return "peertube" in lower_html and ("/api/v1/" in lower_html or "<my-app" in lower_html)


def _ytdlp_has_extractor(url):
    """True if yt-dlp has a site-specific (non-generic) extractor for this URL."""
    try:
        from yt_dlp.extractor import gen_extractor_classes
    except ImportError:
        return False
    for ie in gen_extractor_classes():
        if ie.ie_key() == "Generic":
            continue
        try:
            if ie.suitable(url) and ie.working():
                return True
        except Exception:
            continue
    return False


def _is_html_like(link):
    name = urllib.parse.urlparse(link).path.rsplit("/", 1)[-1]
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return ext in PAGE_EXTENSIONS


def _dir_url(url):
    parsed = urllib.parse.urlparse(url)
    path = parsed.path or "/"
    if not path.endswith("/"):
        last = path.rsplit("/", 1)[-1]
        path = path + "/" if "." not in last else path.rsplit("/", 1)[0] + "/"
    return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, path, "", "", ""))


_UNSAFE = re.compile(r'[<>:"\\|?*\x00-\x1f]')


def _safe_name(part):
    part = _UNSAFE.sub("_", part).strip().rstrip(".")
    return part[:240] or "_"


def _short(exc):
    text = str(exc).strip().splitlines()
    return text[0][:200] if text else exc.__class__.__name__
