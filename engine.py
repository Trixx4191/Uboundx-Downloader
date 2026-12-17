"""
UnboundX download engine.

Works in two phases, shared by the CLI (downloader.py) and the GUI (gui.py):

  1. discover()  works out what kind of site a URL is and lists every file it
                 can find there as Item objects, without downloading anything.
  2. download()  saves the items the user picked (in parallel, resumable).

Sources, tried in this order when mode is "auto":

  github     github.com repos, folders, files, releases and user/org pages
  archive    archive.org items and collections (Internet Archive metadata API)
  wayback    web.archive.org snapshots: every capture under a URL (CDX API)
  gallery    any site gallery-dl supports (Instagram, Reddit, DeviantArt, ...), if installed
  media      any site yt-dlp supports (YouTube, Vimeo, SoundCloud, ...)
  peertube   PeerTube instances
  json       JSON directory listings (nginx autoindex_format json, Caddy)
  listing    HTML directory indexes (Apache, nginx, lighttpd, Caddy, IIS, h5ai, ...)
  page       any other page; optionally rendered in headless Chromium so that
             JavaScript-loaded, lazy-loaded and canvas-drawn media is captured

Progress is reported through a callback as plain dict events.
"""

import hashlib
import json
import mimetypes
import os
import re
import shutil
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from itertools import count

from bs4 import BeautifulSoup

import extract
from extract import ext_of, kind_of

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

MODES = ("auto", "page", "listing", "json", "sitemap", "feed", "s3", "github", "gitlab",
         "archive", "wayback", "gallery", "media", "peertube")
ALL_EXTENSIONS = {"*", "all", "any"}

LISTING_TITLE_MARKERS = ("index of /", "directory listing for", "[to parent directory]")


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
    delay: float = 0.5
    timeout: int = 120
    mode: str = "auto"
    depth: int = 0             # page mode: link levels to follow (0 = this page only)
    render: bool = False       # page mode: load in headless Chromium
    auto_render: bool = True   # page mode: retry rendered when a plain fetch finds nothing
    chunk_size: int = 512 * 1024
    same_host_files: bool = False
    include_assets: bool = False   # page mode: also list scripts/stylesheets/fonts
    save_pages: str = ""           # page mode: save each page's readable content ("text", "md" or "html")
    follow_host: bool = False      # page mode: follow links anywhere on the same host, not just under the start folder
    link_contains: str = ""        # page mode: only follow links whose URL contains this text
    max_items: int = 5000
    workers: int = 4               # files downloaded at the same time
    connections: int = 4           # parallel connections per large file
    segment_min: int = 4 * 1024 * 1024   # files under 2x this use a single connection


_ids = count(1)


@dataclass
class Item:
    url: str
    name: str
    kind: str
    rel: str                     # path relative to the output directory
    source: str = "page"
    size: int = 0
    thumb: str = None            # thumbnail URL for the picker
    title: str = None
    referer: str = None
    fallback: str = None         # tried if url fails (e.g. resized copy of an upgraded image)
    method: str = "http"         # "http" or "ytdlp"
    id: int = field(default_factory=lambda: next(_ids))

    @property
    def ext(self):
        return ext_of(self.name)


class Stopped(Exception):
    pass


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
        self.start_url = normalize_url(opts.url)
        self.base_url = self.start_url
        self.file_root = None
        self.items = []
        self._seen_urls = set()
        self._rels = set()
        self._visited = set()
        self._prefetched = {}
        self._browser = None
        self._playwright = None
        self._lock = threading.Lock()
        self._local = threading.local()
        self._owner_thread = threading.current_thread()
        self._speed = _SpeedMeter()
        self._downloading = False
        self._no_ranges = set()
        self._page_html = {}
        self.stats = {"downloaded": 0, "skipped": 0, "failed": 0, "bytes": 0}

    # ------------------------------------------------------------------ events
    def log(self, text, level="info"):
        self.emit({"status": "log", "level": level, "text": text})

    def _stats(self):
        self.emit({"status": "stats", **self.stats})

    def check_stop(self):
        if self.stop.is_set():
            raise Stopped()

    # ------------------------------------------------------------------ phase 1
    def discover(self):
        """List everything downloadable at the URL. Returns the Items found."""
        import sources
        self.emit({"status": "phase", "phase": "discover"})
        try:
            mode = self.opts.mode
            if mode == "auto":
                mode = self.detect_mode()
            self.log(f"Site type: {mode}")
            handler = {
                "github": sources.github, "archive": sources.internet_archive,
                "wayback": sources.wayback, "gallery": sources.gallery_dl,
                "media": sources.ytdlp, "peertube": sources.peertube,
                "json": Engine._discover_json, "listing": Engine._discover_listing,
                "page": Engine._discover_page,
                "gitlab": sources.gitlab, "s3": sources.s3,
                "sitemap": sources.sitemap, "feed": sources.feed,
            }[mode]
            handler(self)
        except Stopped:
            if len(self.items) < self.opts.max_items:
                self.log("Stopped.", "warn")
        except Exception as exc:
            self.log(f"Discovery error: {_short(exc)}", "error")
        finally:
            self._close_browser()
        self.log(f"Found {len(self.items)} item(s).")
        self.emit({"status": "phase", "phase": "discovered", "count": len(self.items)})
        return self.items

    def detect_mode(self):
        import sources
        url = self.start_url
        parsed = urllib.parse.urlparse(url)
        host = parsed.netloc.lower()
        path = parsed.path.rstrip("/")
        if host in ("github.com", "www.github.com", "raw.githubusercontent.com"):
            return "github"
        if host in ("archive.org", "www.archive.org") and re.match(r"^/(details|download)/", parsed.path):
            return "archive"
        if host == "web.archive.org":
            return "wayback"
        if host in ("gitlab.com", "www.gitlab.com") or host.startswith("gitlab."):
            return "gitlab"
        low = path.lower()
        if low.endswith(".xml.gz") and "sitemap" in low:
            return "sitemap"
        if path == "/videos/browse":
            return "peertube"
        if sources.gallery_dl_matches(url):
            return "gallery"
        if sources.ytdlp_matches(url):
            return "media"
        page = self.fetch(url)
        if page is None:
            return "page"
        self._prefetched[url] = page
        if page.is_json and parse_json_listing(page.text) is not None:
            return "json"
        lower = page.text.lower()
        head = lower[:4000]
        if "<listbucketresult" in head:
            return "s3"
        if "<sitemapindex" in head or "<urlset" in head:
            return "sitemap"
        if "<rss" in head or ("<feed" in head and "w3.org/2005/atom" in head):
            return "feed"
        if "peertube" in lower and ("<my-app" in lower or "/api/v1/" in lower) and \
                path in ("", "/videos/browse", "/videos/local", "/videos/trending", "/videos/recently-added"):
            return "peertube"
        if looks_like_listing(page.text, page.url):
            return "listing"
        return "page"

    def add(self, url, name=None, kind=None, rel=None, mimetype="", **kw):
        """Register a discovered file. Returns the Item, or None if it is a duplicate."""
        self.check_stop()
        if not url or url in self._seen_urls:
            return None
        if len(self.items) >= self.opts.max_items:
            self.log(f"Reached the {self.opts.max_items} item limit; stopping discovery.", "warn")
            raise Stopped()
        self._seen_urls.add(url)
        if kw.get("fallback"):
            self._seen_urls.add(kw["fallback"])
        name = _safe_name(name or filename_from_url(url))
        kind = kind or kind_of(name if "." in name else url, mimetype)
        rel = self._unique_rel(rel or self.rel_for(url, name))
        item = Item(url=url, name=rel.rsplit("/", 1)[-1], kind=kind, rel=rel, **kw)
        self.items.append(item)
        self.emit({"status": "item", "item": item})
        return item

    def _unique_rel(self, rel):
        rel = "/".join(_safe_name(p) for p in rel.replace("\\", "/").split("/") if p and p not in (".", ".."))
        rel = rel or "index"
        if rel not in self._rels:
            self._rels.add(rel)
            return rel
        head, _, tail = rel.rpartition("/")
        stem, dot, ext = tail.rpartition(".")
        if not dot:
            stem, ext = tail, ""
        n = 2
        while True:
            name = f"{stem} ({n}).{ext}" if ext else f"{stem} ({n})"
            candidate = f"{head}/{name}" if head else name
            if candidate not in self._rels:
                self._rels.add(candidate)
                return candidate
            n += 1

    def rel_for(self, url, name=None):
        root = urllib.parse.urlparse(self.file_root or self.base_url)
        u = urllib.parse.urlparse(url)
        path = urllib.parse.unquote(u.path)
        root_path = urllib.parse.unquote(root.path)
        if u.netloc == root.netloc and path.startswith(root_path):
            rel = path[len(root_path):]
        else:
            rel = f"_external/{u.netloc}{path}"
        if name:
            rel = rel.rstrip("/").rsplit("/", 1)[0] + "/" + name if "/" in rel.rstrip("/") else name
        return rel

    # ------------------------------------------------------------------ fetching
    def fetch(self, url, accept_json=False, quiet=False):
        """GET a page with retries. Returns a Page or None."""
        if not accept_json and url in self._prefetched:
            return self._prefetched.pop(url)
        headers = {"Accept": "application/json"} if accept_json else None
        for attempt in range(1, 4):
            self.check_stop()
            try:
                r = self.session.get(url, timeout=30, headers=headers)
                r.raise_for_status()
                ctype = r.headers.get("content-type", "").lower()
                return Page(url=str(r.url), text=r.text, is_json="json" in ctype)
            except Exception as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status in (401, 403, 404, 410, 451):
                    if not quiet:
                        hint = {401: "login required", 403: "access denied (site blocks automated clients)",
                                404: "not found", 410: "gone", 451: "unavailable for legal reasons"}[status]
                        self.log(f"HTTP {status} {hint}: {url}", "error")
                    return None
                if attempt == 3:
                    if not quiet:
                        self.log(f"Giving up on {url}: {_short(exc)}", "error")
                    return None
                time.sleep(attempt * 2)
        return None

    def get_json(self, url, params=None, headers=None, timeout=60, tries=2):
        h = {"Accept": "application/json"}
        h.update(headers or {})
        for attempt in range(1, tries + 1):
            self.check_stop()
            try:
                r = self.session.get(url, params=params, headers=h, timeout=timeout)
                r.raise_for_status()
                return r.json()
            except Exception as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if attempt == tries or (status and status < 500 and status != 429):
                    raise
                self.log(f"{urllib.parse.urlparse(url).netloc} is slow to answer; retrying...", "warn")
                time.sleep(3)

    def render(self, url):
        """Load a page in headless Chromium, scroll it, and return (Page, captured_media)."""
        try:
            from playwright.sync_api import sync_playwright
            if self._browser is None and not _playwright_driver_ok():
                raise ImportError("Playwright driver is missing")
        except ImportError as exc:
            return self._render_with_chromium_cli(url, exc)
        try:
            if self._browser is None:
                self._playwright = sync_playwright().start()
                try:
                    self._browser = self._playwright.chromium.launch(headless=True)
                except Exception:
                    exe = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
                    if not exe:
                        raise
                    self._browser = self._playwright.chromium.launch(headless=True, executable_path=exe)
            context = self._browser.new_context(user_agent=self.session.headers.get("User-Agent"),
                                                viewport={"width": 1366, "height": 900})
            page = context.new_page()
            captured = {}

            def on_response(resp):
                try:
                    ctype = (resp.headers.get("content-type") or "").split(";")[0].lower()
                    if not ctype.startswith(("image/", "video/", "audio/", "application/pdf", "application/zip")) \
                            and "mpegurl" not in ctype:
                        return
                    size = int(resp.headers.get("content-length") or 0)
                    if ctype.startswith("image/") and 0 < size < 2048:
                        return  # tracking pixels, spacers
                    if resp.url.startswith("http"):
                        captured[resp.url] = (ctype, size)
                except Exception:
                    pass

            page.on("response", on_response)
            page.goto(url, wait_until="domcontentloaded", timeout=self.opts.timeout * 1000)
            try:
                page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                pass
            # Scroll down in steps so lazy loaders and infinite scroll fire.
            last_height = 0
            for _ in range(25):
                self.check_stop()
                height = page.evaluate("() => { window.scrollBy(0, window.innerHeight * 0.9);"
                                       " return document.body ? document.body.scrollHeight : 0 }")
                page.wait_for_timeout(400)
                at_bottom = page.evaluate("() => window.innerHeight + window.scrollY >= "
                                          "(document.body ? document.body.scrollHeight : 0) - 4")
                if at_bottom and height == last_height:
                    break
                last_height = height
            try:
                page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass
            # Ask the live DOM what is actually displayed: current image sources,
            # computed CSS backgrounds, and video/audio sources set by JavaScript.
            live = page.evaluate("""() => {
                const out = new Set();
                document.querySelectorAll('img').forEach(i => { if (i.currentSrc) out.add(i.currentSrc); });
                document.querySelectorAll('video, audio, source').forEach(v => {
                    if (v.currentSrc) out.add(v.currentSrc); if (v.src) out.add(v.src);
                    if (v.poster) out.add(v.poster); });
                document.querySelectorAll('*').forEach(e => {
                    const bg = getComputedStyle(e).backgroundImage;
                    if (bg && bg !== 'none')
                        for (const m of bg.matchAll(/url\\(["']?([^"')]+)["']?\\)/g)) out.add(m[1]);
                });
                return Array.from(out).filter(u => u.startsWith('http'));
            }""")
            html = page.content()
            final = page.url
            context.close()
            for u in live:
                captured.setdefault(u, ("", 0))
            return Page(url=final, text=html, is_json=False), captured
        except Stopped:
            raise
        except Exception as exc:
            self._close_browser()
            return self._render_with_chromium_cli(url, exc)

    def _render_with_chromium_cli(self, url, why):
        """Fallback when Playwright is missing or broken: ask a local Chrome/Chromium for the rendered DOM."""
        exe = next((shutil.which(n) for n in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
                                              "chrome", "msedge", "brave-browser") if shutil.which(n)), None)
        if not exe:
            self.log(f"Render failed for {url}: {_short(why)}. Install Playwright "
                     "(pip install playwright && playwright install chromium) or Chrome/Chromium.", "error")
            return None, {}
        if not getattr(self, "_cli_render_noted", False):
            self.log(f"Playwright unavailable ({_short(why)[:80]}); rendering with {os.path.basename(exe)} instead.",
                     "warn")
            self._cli_render_noted = True
        import subprocess
        cmd = [exe, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars", "--mute-audio",
               f"--user-agent={self.session.headers.get('User-Agent', DEFAULT_HEADERS['User-Agent'])}",
               "--window-size=1366,4000", "--virtual-time-budget=15000", "--dump-dom", url]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=self.opts.timeout)
        except Exception as exc:
            self.log(f"Render failed for {url}: {_short(exc)}", "error")
            return None, {}
        if not proc.stdout.strip():
            self.log(f"Render failed for {url}: browser returned nothing", "error")
            return None, {}
        return Page(url=url, text=proc.stdout, is_json=False), {}

    def _close_browser(self):
        try:
            if self._browser:
                self._browser.close()
            if self._playwright:
                self._playwright.stop()
        except Exception:
            pass
        self._browser = self._playwright = None

    # ------------------------------------------------------------------ built-in sources
    def _discover_listing(self):
        self.base_url = dir_url(self.start_url)
        stack = [self.base_url]
        while stack:
            url = stack.pop()
            if url in self._visited:
                continue
            self._visited.add(url)
            self.emit({"status": "scan", "url": url})
            page = self.fetch(url)
            if page is None:
                continue
            if page.is_json:
                self._walk_json_listing(page.text, page.url, stack)
                continue
            soup = BeautifulSoup(page.text, "html.parser")
            subdirs = []
            for a in soup.find_all("a", href=True):
                href = a["href"].strip()
                if not href or href.startswith(("?", "#", "javascript:", "mailto:")):
                    continue
                link = urllib.parse.urljoin(page.url, href).split("#", 1)[0]
                if not self.under_base(link):
                    continue
                if link.split("?", 1)[0].endswith("/"):
                    if "?" not in link and link not in self._visited:
                        subdirs.append(link)
                else:
                    self.add(link, source="listing", thumb=link if kind_of(link) == "image" else None)
            stack.extend(reversed(subdirs))

    def _discover_json(self):
        self.base_url = dir_url(self.start_url)
        stack = [self.base_url]
        while stack:
            url = stack.pop()
            if url in self._visited:
                continue
            self._visited.add(url)
            self.emit({"status": "scan", "url": url})
            page = self.fetch(url, accept_json=True)
            if page is not None:
                self._walk_json_listing(page.text, page.url, stack)

    def _walk_json_listing(self, text, url, stack):
        entries = parse_json_listing(text)
        if entries is None:
            self.log(f"Not a JSON listing: {url}", "warn")
            return
        base = dir_url(url)
        for name, is_dir, size in entries:
            link = urllib.parse.urljoin(base, urllib.parse.quote(name.strip("/")) + ("/" if is_dir else ""))
            if is_dir:
                if self.under_base(link):
                    stack.append(link)
            else:
                self.add(link, source="json", size=size, thumb=link if kind_of(link) == "image" else None)

    def _discover_page(self):
        parsed = urllib.parse.urlparse(self.start_url)
        self.base_url = self.start_url.split("?", 1)[0].rsplit("/", 1)[0] + "/"
        self.file_root = f"{parsed.scheme}://{parsed.netloc}/"
        host = parsed.netloc
        queue = [(self.start_url, self.opts.depth)]
        while queue:
            url, depth = queue.pop(0)
            if url in self._visited:
                continue
            self._visited.add(url)
            before = len(self.items)
            # Always try a plain fetch first; only render pages that come back near-empty,
            # so static pages are never needlessly (and sometimes unsuccessfully) rendered.
            page, pages = self._scan_page(url, False)
            empty = page is None or len(page.text) < 1500 or (len(self.items) == before and not self.opts.save_pages)
            if empty and (self.opts.render or self.opts.auto_render):
                self.log("Loading the page in a headless browser for JavaScript content.", "warn")
                page2, pages2 = self._scan_page(url, True)
                if page2 is not None:
                    page, pages = page2, pages2
            if self.opts.save_pages and page is not None:
                self._add_page_item(page)
            if depth > 0:
                for link in pages:
                    if link in self._visited:
                        continue
                    if self.opts.link_contains and self.opts.link_contains not in link:
                        continue
                    same_host = urllib.parse.urlparse(link).netloc == host
                    if self.under_base(link) or (self.opts.follow_host and same_host):
                        queue.append((link, depth - 1))
            if queue:
                time.sleep(self.opts.delay)

    def _add_page_item(self, page):
        fmt = self.opts.save_pages
        ext = {"text": "txt", "md": "md", "html": "html"}.get(fmt, "txt")
        title = ""
        if fmt != "html":
            title, _ = extract.readable(page.text, page.url, "text")
        parsed = urllib.parse.urlparse(page.url)
        slug = urllib.parse.unquote(parsed.path).strip("/")
        folder = slug.rsplit("/", 1)[0] if "/" in slug else ""
        stem = _safe_name(title or (slug.rsplit("/", 1)[-1] or parsed.netloc))[:120]
        rel = "/".join(p for p in (parsed.netloc, folder, f"{stem}.{ext}") if p)
        item = self.add(page.url, kind="page", rel=rel, source=parsed.netloc, method="page",
                        title=title or None)
        if item is not None:
            self._page_html[item.id] = (page.text, page.url)

    def _scan_page(self, url, rendered):
        import sources
        self.emit({"status": "scan", "url": url})
        captured = {}
        if rendered:
            page, captured = self.render(url)
        else:
            page = self.fetch(url)
        if page is None:
            return None, []
        files, pages = extract.extract(page.text, page.url)
        host = urllib.parse.urlparse(self.start_url).netloc
        for f in files:
            link = f["url"]
            if f.get("embed"):
                if sources.ytdlp_matches(link):
                    sources.ytdlp(self, link, referer=page.url)
                continue
            kind = kind_of(link)
            if kind == "code" and not self.opts.include_assets:
                continue
            if self.opts.same_host_files and urllib.parse.urlparse(link).netloc != host:
                continue
            if kind == "page":  # extension-less media URL from an <img>/<video> tag
                kind = "image" if f["thumb"] is None else "other"
            self.add(link, kind=kind, source=urllib.parse.urlparse(link).netloc,
                     thumb=f["thumb"] or (link if kind == "image" else None),
                     title=f["title"], referer=page.url, fallback=f["fallback"])
        for link, (ctype, size) in captured.items():
            best, fallback = extract.unwrap(link)
            kind = kind_of(best, ctype)
            if kind in ("page", "code") or best in self._seen_urls or link in self._seen_urls:
                continue
            name = filename_from_url(best)
            if "." not in name and ctype:
                name += mimetypes.guess_extension(ctype) or ""
            self.add(best, name=name, kind=kind, source=f"{urllib.parse.urlparse(best).netloc} (live)", size=size,
                     thumb=link if kind == "image" else None, referer=page.url, fallback=fallback)
        return page, pages

    def under_base(self, link):
        b = urllib.parse.urlparse(self.base_url)
        u = urllib.parse.urlparse(link)
        return u.netloc == b.netloc and urllib.parse.unquote(u.path).startswith(urllib.parse.unquote(b.path))

    # ------------------------------------------------------------------ phase 2
    def download(self, items):
        """Download the given items in parallel. Returns stats.

        Up to `workers` items run at once (direct files and yt-dlp media share the
        pool). Large files that support HTTP Range are additionally split across
        `connections` parallel connections each.
        """
        items = [i for i in items if i is not None]
        self.emit({"status": "phase", "phase": "download", "count": len(items)})
        self._speed = _SpeedMeter(sum(i.size for i in items if i.size))
        ticker = threading.Thread(target=self._speed_ticker, daemon=True)
        self._downloading = True
        ticker.start()
        # Biggest known files first so they don't end up running alone at the end.
        order = sorted(items, key=lambda i: -(i.size or 0))
        try:
            with ThreadPoolExecutor(max_workers=max(1, self.opts.workers), thread_name_prefix="dl") as pool:
                for future in [pool.submit(self._download_any, it) for it in order]:
                    future.result()
        finally:
            self._downloading = False
            ticker.join(timeout=2)
        self.emit({"status": "phase", "phase": "done", **self.stats})
        return self.stats

    def _download_any(self, item):
        try:
            if item.method == "ytdlp":
                self._download_media(item)
            elif item.method == "page":
                self._download_page(item)
            else:
                self._download_one(item)
        except Stopped:
            pass
        except Exception as exc:  # never let one item kill the pool
            self._bump("failed")
            self.emit({"status": "dl_fail", "id": item.id, "name": item.name, "url": item.url, "error": _short(exc)})

    def _speed_ticker(self):
        while self._downloading:
            time.sleep(0.5)
            bps, done, total = self._speed.sample()
            eta = (total - done) / bps if bps > 0 and total > done else None
            self.emit({"status": "speed", "bps": bps, "done": done, "total": total, "eta": eta})

    def run(self, filter_fn=None):
        """Discover then download everything (optionally filtered). Used by the CLI."""
        items = self.discover()
        if filter_fn:
            items = [i for i in items if filter_fn(i)]
        if self.stop.is_set():
            return self.stats
        return self.download(items)

    def _bump(self, key, amount=1):
        with self._lock:
            self.stats[key] += amount
        self._stats()

    def thread_session(self):
        """A session for the calling thread (curl_cffi sessions are not thread-safe)."""
        if threading.current_thread() is self._owner_thread:
            return self.session
        s = getattr(self._local, "session", None)
        if s is None:
            if type(self.session).__module__.startswith("curl_cffi"):
                from curl_cffi import requests as curl_requests
                s = curl_requests.Session(impersonate="chrome120")
            else:
                s = type(self.session)()
            s.headers.update(dict(self.session.headers))
            self._local.session = s
        return s

    def _download_one(self, item):
        if self.stop.is_set():
            return
        local = os.path.join(self.opts.output_dir, *item.rel.split("/"))
        if os.path.exists(local):
            self._bump("skipped")
            self.emit({"status": "dl_skip", "id": item.id, "name": item.name})
            return
        os.makedirs(os.path.dirname(local), exist_ok=True)
        self.emit({"status": "dl_start", "id": item.id, "name": item.name, "url": item.url})
        urls = [item.url] + ([item.fallback] if item.fallback else [])
        error = "failed"
        for url in urls:
            for attempt in range(1, 4):
                if self.stop.is_set():
                    return
                try:
                    done = self._fetch_to_file(item, url, local)
                    self._bump("downloaded")
                    self._bump("bytes", done)
                    self.emit({"status": "dl_done", "id": item.id, "name": item.name, "bytes": done})
                    if self.opts.delay:
                        time.sleep(self.opts.delay)
                    return
                except Stopped:
                    return
                except _Permanent as exc:
                    error = str(exc)
                    break  # try the fallback URL
                except Exception as exc:
                    error = _short(exc)
                    if attempt < 3:
                        time.sleep(attempt * 2)
        self._bump("failed")
        self.emit({"status": "dl_fail", "id": item.id, "name": item.name, "url": item.url, "error": error})

    def _headers(self, item, extra=None):
        headers = {"Accept": "*/*", "Accept-Encoding": "identity"}
        if item.referer:
            headers["Referer"] = item.referer
        headers.update(extra or {})
        return headers

    def _check_response(self, item, r):
        if r.status_code in (400, 401, 403, 404, 410):
            raise _Permanent(f"HTTP {r.status_code}")
        r.raise_for_status()
        ctype = r.headers.get("content-type", "").lower()
        if "text/html" in ctype and item.kind not in ("page", "other", "document") \
                and not item.name.lower().endswith((".htm", ".html")):
            raise _Permanent("server returned a web page instead of the file (login or hotlink protection?)")

    def _fetch_to_file(self, item, url, local):
        session = self.thread_session()
        part, meta = local + ".part", local + ".part.json"
        have = os.path.getsize(part) if os.path.exists(part) else 0

        # A segmented download in progress: resume it.
        if os.path.exists(meta) and have:
            state = _load_json(meta)
            if state and state.get("url") == url:
                return self._segmented(item, url, local, state["total"], state)
            os.remove(meta)
            os.remove(part)
            have = 0

        if have:  # single-stream resume
            r = session.get(url, stream=True, timeout=self.opts.timeout,
                            headers=self._headers(item, {"Range": f"bytes={have}-"}))
            if r.status_code == 416:
                os.replace(part, local)
                return 0
            self._check_response(item, r)
            if r.status_code != 206:
                have = 0
            return self._stream(item, r, part, local, have)

        # Probe with a one-byte range request: tells us the size and whether ranges work.
        # If the server ignores the range we simply stream the full response we got.
        r = session.get(url, stream=True, timeout=self.opts.timeout, headers=self._headers(item, {"Range": "bytes=0-0"}))
        self._check_response(item, r)
        total = _range_total(r)
        if r.status_code == 206 and total:
            r.close()
            if self.opts.connections > 1 and total >= self.opts.segment_min * 2 and url not in self._no_ranges:
                return self._segmented(item, url, local, total, None)
            r = session.get(url, stream=True, timeout=self.opts.timeout, headers=self._headers(item))
            self._check_response(item, r)
        return self._stream(item, r, part, local, 0)

    def _stream(self, item, r, part, local, have):
        total = int(r.headers.get("content-length", 0) or 0) + have
        done = have
        last = 0.0
        with open(part, "ab" if have else "wb") as fh:
            for chunk in r.iter_content(chunk_size=self.opts.chunk_size):
                if self.stop.is_set():
                    raise Stopped()  # .part kept for resume
                if chunk:
                    fh.write(chunk)
                    done += len(chunk)
                    self._speed.add(len(chunk))
                    now = time.monotonic()
                    if now - last > 0.2:
                        last = now
                        self.emit({"status": "dl_progress", "id": item.id, "name": item.name,
                                   "done": done, "total": total})
        os.replace(part, local)
        self.emit({"status": "dl_progress", "id": item.id, "name": item.name, "done": done, "total": done})
        return done - have

    def _segmented(self, item, url, local, total, state):
        """Download one file over several connections, with work stealing and resume."""
        part, meta = local + ".part", local + ".part.json"
        if state is None:
            n = max(1, min(self.opts.connections, total // self.opts.segment_min))
            size = total // n
            segs = [[i * size, (total - 1) if i == n - 1 else (i + 1) * size - 1, 0] for i in range(n)]
            with open(part, "wb") as fh:
                fh.truncate(total)
            state = {"url": url, "total": total, "segments": segs}
            _save_json(meta, state)
        segs = state["segments"]  # each: [start, end, bytes_done]
        lock = threading.Lock()
        active = set()
        resumed = sum(s[2] for s in segs)
        failure = []
        self.emit({"status": "log", "level": "dim",
                   "text": f"{item.name}: {human_size(total)} over {min(self.opts.connections, len(segs))} connections"})

        def remaining(seg):
            return seg[1] - (seg[0] + seg[2]) + 1

        def next_segment():
            """Pick an unstarted segment, or split the largest one still running (work stealing)."""
            with lock:
                for idx, seg in enumerate(segs):
                    if idx not in active and remaining(seg) > 0:
                        active.add(idx)
                        return idx
                best = max(active, key=lambda i: remaining(segs[i]), default=None)
                if best is None or remaining(segs[best]) < self.opts.segment_min * 2:
                    return None
                seg = segs[best]
                pos = seg[0] + seg[2]
                mid = pos + remaining(seg) // 2
                segs.append([mid, seg[1], 0])
                seg[1] = mid - 1
                active.add(len(segs) - 1)
                return len(segs) - 1

        def worker():
            session = self.thread_session()
            fh = open(part, "r+b")
            try:
                while not failure:
                    idx = next_segment()
                    if idx is None:
                        return
                    for attempt in range(1, 4):
                        try:
                            self._fetch_segment(item, url, session, fh, segs, idx, lock)
                            break
                        except Stopped:
                            raise
                        except Exception as exc:
                            if attempt == 3:
                                failure.append(exc)
                                return
                            time.sleep(attempt)
                    with lock:
                        active.discard(idx)
            finally:
                fh.close()

        stop_saver = threading.Event()

        def saver():
            last_emit = 0.0
            while not stop_saver.wait(0.25):
                with lock:
                    done = sum(s[2] for s in segs)
                    snapshot = {"url": url, "total": total, "segments": [list(s) for s in segs]}
                self.emit({"status": "dl_progress", "id": item.id, "name": item.name, "done": done, "total": total})
                if time.monotonic() - last_emit > 2:
                    _save_json(meta, snapshot)
                    last_emit = time.monotonic()

        saver_thread = threading.Thread(target=saver, daemon=True)
        saver_thread.start()
        threads = [threading.Thread(target=self._guard(worker, failure), daemon=True)
                   for _ in range(min(self.opts.connections, max(1, len(segs))))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        stop_saver.set()
        saver_thread.join()
        with lock:
            _save_json(meta, {"url": url, "total": total, "segments": segs})
            done = sum(s[2] for s in segs)
        if self.stop.is_set():
            raise Stopped()
        if failure:
            exc = failure[0]
            if isinstance(exc, _NoRanges):  # server stopped honouring ranges: start over as one stream
                self._no_ranges.add(url)
                os.remove(meta)
                os.remove(part)
            raise exc
        if done < total:
            raise IOError(f"incomplete: {done} of {total} bytes")
        os.remove(meta)
        os.replace(part, local)
        self.emit({"status": "dl_progress", "id": item.id, "name": item.name, "done": total, "total": total})
        return total - resumed

    def _guard(self, fn, failure):
        def run():
            try:
                fn()
            except Stopped:
                pass
            except Exception as exc:
                failure.append(exc)
        return run

    def _fetch_segment(self, item, url, session, fh, segs, idx, lock):
        with lock:
            start, end, done = segs[idx]
        if start + done > end:
            return
        r = session.get(url, stream=True, timeout=self.opts.timeout,
                        headers=self._headers(item, {"Range": f"bytes={start + done}-{end}"}))
        if r.status_code != 206:
            r.close()
            raise _NoRanges(f"range request answered with HTTP {r.status_code}")
        try:
            pos = start + done
            for chunk in r.iter_content(chunk_size=256 * 1024):
                if self.stop.is_set():
                    raise Stopped()
                if not chunk:
                    continue
                with lock:
                    limit = segs[idx][1]  # may shrink if another connection stole half of this segment
                take = chunk[:max(0, limit - pos + 1)]
                if take:
                    fh.seek(pos)
                    fh.write(take)
                    pos += len(take)
                    self._speed.add(len(take))
                    with lock:
                        segs[idx][2] += len(take)
                if pos > limit:
                    break
        finally:
            r.close()

    def _download_page(self, item):
        if self.stop.is_set():
            return
        local = os.path.join(self.opts.output_dir, *item.rel.split("/"))
        if os.path.exists(local):
            self._bump("skipped")
            self.emit({"status": "dl_skip", "id": item.id, "name": item.name})
            return
        os.makedirs(os.path.dirname(local), exist_ok=True)
        self.emit({"status": "dl_start", "id": item.id, "name": item.name, "url": item.url})
        html, url = self._page_html.pop(item.id, (None, item.url))
        if html is None:
            page = self.fetch(url)
            if (page is None or len(page.text) < 1500) and self.opts.render:
                page = self.render(url)[0] or page
            html = page.text if page else None
        if html is None:
            self._bump("failed")
            self.emit({"status": "dl_fail", "id": item.id, "name": item.name, "url": url,
                       "error": "could not fetch the page"})
            return
        fmt = self.opts.save_pages or "text"
        if fmt == "html":
            data = html.encode("utf-8", "replace")
        else:
            title, body = extract.readable(html, url, fmt)
            header = f"{title}\n\n" if title and fmt == "text" else ""
            data = (header + body + f"\n\nSource: {url}\n").encode("utf-8", "replace")
        with open(local, "wb") as fh:
            fh.write(data)
        self._bump("downloaded")
        self._bump("bytes", len(data))
        self.emit({"status": "dl_done", "id": item.id, "name": item.name, "bytes": len(data)})

    def _download_media(self, item):
        try:
            from yt_dlp import YoutubeDL
        except ImportError:
            self.log("yt-dlp is not installed: pip install yt-dlp", "error")
            return
        if self.stop.is_set():
            return
        label = item.title or item.name
        self.emit({"status": "dl_start", "id": item.id, "name": label, "url": item.url})
        stem = os.path.join(self.opts.output_dir, *item.rel.split("/"))
        state = {"bytes": 0, "last": {}}

        def hook(data):
            if self.stop.is_set():
                raise Stopped()
            fname = data.get("filename") or ""
            got = data.get("downloaded_bytes") or 0
            prev = state["last"].get(fname, 0)
            if got > prev:
                self._speed.add(got - prev)
                state["last"][fname] = got
            if data.get("status") == "downloading":
                self.emit({"status": "dl_progress", "id": item.id, "name": label, "done": got,
                           "total": data.get("total_bytes") or data.get("total_bytes_estimate") or 0})
            elif data.get("status") == "finished":
                state["bytes"] += data.get("total_bytes") or got

        ffmpeg = find_ffmpeg()
        opts = {
            "outtmpl": stem + ".%(ext)s",
            "format": "bv*+ba/b" if ffmpeg else "b/bv*+ba",
            "merge_output_format": "mp4",
            "continuedl": True, "overwrites": False, "noplaylist": True,
            "retries": 5, "fragment_retries": 10, "socket_timeout": self.opts.timeout,
            "concurrent_fragment_downloads": max(1, self.opts.connections),
            "quiet": True, "no_warnings": True, "noprogress": True,
            "progress_hooks": [hook], "logger": _QuietLogger(),
            "http_headers": {"User-Agent": self.session.headers.get("User-Agent", DEFAULT_HEADERS["User-Agent"])},
        }
        if ffmpeg:
            opts["ffmpeg_location"] = ffmpeg
        if item.referer:
            opts["http_headers"]["Referer"] = item.referer
        try:
            with YoutubeDL(opts) as ydl:
                ydl.download([item.url])
            self._bump("downloaded")
            self._bump("bytes", state["bytes"])
            self.emit({"status": "dl_done", "id": item.id, "name": label, "bytes": state["bytes"]})
        except Stopped:
            return
        except Exception as exc:
            self._bump("failed")
            self.emit({"status": "dl_fail", "id": item.id, "name": label, "url": item.url, "error": _short(exc)})
        if self.opts.delay:
            time.sleep(self.opts.delay)


# ---------------------------------------------------------------------- helpers

class _Permanent(Exception):
    pass


class _NoRanges(Exception):
    pass


class _SpeedMeter:
    """Thread-safe byte counter with a smoothed bytes/second reading."""

    def __init__(self, total=0):
        self.total = total
        self.done = 0
        self._lock = threading.Lock()
        self._last_t = time.monotonic()
        self._last_done = 0
        self.bps = 0.0

    def add(self, n):
        with self._lock:
            self.done += n

    def sample(self):
        with self._lock:
            now = time.monotonic()
            dt = max(1e-6, now - self._last_t)
            inst = (self.done - self._last_done) / dt
            self.bps = inst if self.bps == 0 else 0.7 * self.bps + 0.3 * inst
            self._last_t, self._last_done = now, self.done
            return self.bps, self.done, max(self.total, self.done)


def _range_total(r):
    """Total size from a Content-Range header like 'bytes 0-0/12345'."""
    value = r.headers.get("content-range", "")
    if "/" in value:
        tail = value.rsplit("/", 1)[1].strip()
        if tail.isdigit():
            return int(tail)
    return 0


def _load_json(path):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(data, fh)
    os.replace(tmp, path)


def find_ffmpeg():
    """System ffmpeg, or the copy bundled with the imageio-ffmpeg package."""
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


class _QuietLogger:
    def debug(self, msg):
        pass

    info = warning = error = debug


@dataclass
class Page:
    url: str
    text: str
    is_json: bool


def _playwright_driver_ok():
    """True if Playwright's Node driver exists (some distro packages ship without it)."""
    try:
        from playwright._impl._driver import compute_driver_executable
        exe = compute_driver_executable()
        paths = exe if isinstance(exe, (tuple, list)) else (exe,)
        return all(os.path.exists(str(p)) for p in paths)
    except Exception:
        return True  # unknown layout: let Playwright try


def normalize_url(url):
    url = (url or "").strip()
    if url and not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.I):
        url = "https://" + url
    return url


def looks_like_listing(html, url):
    lower = html.lower()
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.string.lower() if soup.title and soup.title.string else ""
    h1 = soup.find("h1")
    heading = h1.get_text(" ", strip=True).lower() if h1 else ""
    if any(m in title or m in heading for m in LISTING_TITLE_MARKERS):
        return True
    if "[to parent directory]" in lower or "_h5ai" in lower:
        return True
    if '<meta name="generator" content="caddy' in lower:
        return True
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
    has_parent = any(h in ("../", "..") for h in anchors) or "parent directory" in lower
    return has_parent and children / len(anchors) >= 0.6


def parse_json_listing(text):
    """Parse nginx/Caddy-style JSON listings into [(name, is_dir, size)], or None."""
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
        try:
            size = int(item.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        entries.append((str(name), bool(is_dir), size))
    return entries


def dir_url(url):
    parsed = urllib.parse.urlparse(url)
    path = parsed.path or "/"
    if not path.endswith("/"):
        last = path.rsplit("/", 1)[-1]
        path = path + "/" if "." not in last else path.rsplit("/", 1)[0] + "/"
    return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, path, "", "", ""))


def filename_from_url(url):
    parsed = urllib.parse.urlparse(url)
    name = urllib.parse.unquote(parsed.path.rstrip("/").rsplit("/", 1)[-1]) or parsed.netloc or "index"
    if parsed.query and "." not in name:
        name += "_" + hashlib.md5(parsed.query.encode()).hexdigest()[:8]
    return name


_UNSAFE = re.compile(r'[<>:"\\|?*\x00-\x1f]')


def _safe_name(part):
    part = _UNSAFE.sub("_", str(part)).strip().rstrip(".")
    if len(part) > 200:
        stem, dot, ext = part.rpartition(".")
        part = (stem[:190] + dot + ext) if dot and len(ext) < 10 else part[:200]
    return part or "_"


def _short(exc):
    text = str(exc).strip().splitlines()
    return text[0][:200] if text else exc.__class__.__name__


def human_size(n):
    if not n:
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
