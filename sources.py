"""
Site-specific discovery for UnboundX. Each function takes an Engine and calls
engine.add(...) for every file it finds.

APIs used (all public, no login):
  GitHub            https://api.github.com  (set GITHUB_TOKEN to raise the 60 requests/hour limit)
  Internet Archive  https://archive.org/metadata/<id>, /services/search/v1/scrape
  Wayback Machine   https://web.archive.org/cdx/search/cdx
  gallery-dl        `python -m gallery_dl -J <url>` (optional, pip install gallery-dl)
  yt-dlp            flat playlist extraction (python package)
  PeerTube          /api/v1/videos
  GitLab            https://<host>/api/v4  (set GITLAB_TOKEN for private/self-hosted projects)
  S3 / object store ListBucketResult XML (AWS S3, DigitalOcean Spaces, Cloudflare R2, MinIO, GCS XML)
  Sitemaps          sitemap.xml / sitemapindex (gzip supported)
  RSS / Atom        feed enclosures, media:content and item pages (podcasts, blog media)
"""

import json
import os
import re
import subprocess
import sys
import threading
import urllib.parse

import extract
from engine import Stopped, filename_from_url, resolve_cfg

# ----------------------------------------------------------------------------- GitHub

GITHUB_API = "https://api.github.com"


def _gh(engine, path, params=None):
    token = os.environ.get("GITHUB_TOKEN") or resolve_cfg("GITHUB_TOKEN", "")
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    engine.check_stop()
    r = engine.session.get(GITHUB_API + path, params=params, headers=headers, timeout=60)
    if r.status_code == 403 and "rate limit" in r.text.lower():
        raise RuntimeError("GitHub API rate limit reached. Set the GITHUB_TOKEN environment variable "
                           "(or GITHUB_TOKEN in config.py) and try again.")
    if r.status_code == 404:
        raise RuntimeError(f"GitHub: not found or private: {path}")
    r.raise_for_status()
    return r.json()


def github(engine):
    u = urllib.parse.urlparse(engine.start_url)
    parts = [urllib.parse.unquote(p) for p in u.path.split("/") if p]

    if u.netloc == "raw.githubusercontent.com" and len(parts) >= 4:
        engine.add(engine.start_url, source="github", rel="/".join([parts[1]] + parts[3:]))
        return
    if not parts:
        raise RuntimeError("Enter a GitHub user, repository, folder, file or releases URL.")

    owner = parts[0]
    if len(parts) == 1:  # user or organisation: every public repository as a zip
        page = 1
        while True:
            repos = _gh(engine, f"/users/{owner}/repos", {"per_page": 100, "page": page, "sort": "updated"})
            if not repos:
                break
            for repo in repos:
                branch = repo.get("default_branch") or "main"
                engine.add(f"https://codeload.github.com/{owner}/{repo['name']}/zip/refs/heads/{branch}",
                           name=f"{repo['name']}-{branch}.zip", kind="archive", source="github",
                           rel=f"{owner}/{repo['name']}-{branch}.zip", size=(repo.get("size") or 0) * 1024,
                           title=f"{repo['name']}  {repo.get('description') or ''}".strip(),
                           thumb=(repo.get("owner") or {}).get("avatar_url"))
            page += 1
        return

    repo = parts[1][:-4] if parts[1].endswith(".git") else parts[1]
    rest = parts[2:]
    info = _gh(engine, f"/repos/{owner}/{repo}")
    ref = info.get("default_branch") or "main"
    engine.log(f"GitHub repository {owner}/{repo} (default branch {ref})")

    if rest[:1] == ["releases"]:
        if rest[1:2] == ["download"]:
            engine.add(engine.start_url, source="github", rel=f"{repo}/releases/{'/'.join(rest[2:])}")
            return
        tag = rest[2] if rest[1:2] == ["tag"] and len(rest) > 2 else None
        _gh_releases(engine, owner, repo, tag)
        return

    sub = ""
    if rest[:1] in (["tree"], ["blob"]) and len(rest) > 1:
        ref = rest[1]
        sub = "/".join(rest[2:])
        if rest[0] == "blob":
            raw = f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{urllib.parse.quote(sub)}"
            engine.add(raw, source="github", rel=f"{repo}/{sub}", thumb=raw if extract.kind_of(sub) == "image" else None)
            return

    if not sub:
        engine.add(f"https://codeload.github.com/{owner}/{repo}/zip/refs/heads/{ref}",
                   name=f"{repo}-{ref}.zip", kind="archive", source="github", rel=f"{repo}-{ref}.zip",
                   title=f"Source code ({ref}) as zip", size=(info.get("size") or 0) * 1024)
        try:
            _gh_releases(engine, owner, repo, None)
        except RuntimeError as exc:
            engine.log(str(exc), "warn")

    tree = _gh(engine, f"/repos/{owner}/{repo}/git/trees/{urllib.parse.quote(ref, safe='')}", {"recursive": "1"})
    if tree.get("truncated"):
        engine.log("Repository is very large; GitHub returned only part of the file list. "
                   "Use the source zip for everything.", "warn")
    prefix = sub.rstrip("/") + "/" if sub else ""
    for entry in tree.get("tree", []):
        if entry.get("type") != "blob":
            continue
        path = entry["path"]
        if prefix and not path.startswith(prefix):
            continue
        raw = f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{urllib.parse.quote(path)}"
        kind = extract.kind_of(path)
        engine.add(raw, source="github", rel=f"{repo}/{path}", size=entry.get("size") or 0,
                   kind=None if kind != "page" else "other", thumb=raw if kind == "image" else None)


def _gh_releases(engine, owner, repo, tag):
    if tag:
        releases = [_gh(engine, f"/repos/{owner}/{repo}/releases/tags/{urllib.parse.quote(tag)}")]
    else:
        releases = _gh(engine, f"/repos/{owner}/{repo}/releases", {"per_page": 100})
    for rel in releases:
        tag_name = rel.get("tag_name") or "release"
        for asset in rel.get("assets", []):
            engine.add(asset["browser_download_url"], name=asset["name"], source="github",
                       rel=f"{repo}/releases/{tag_name}/{asset['name']}", size=asset.get("size") or 0,
                       title=f"{tag_name}: {asset['name']}")


# ----------------------------------------------------------------------------- Internet Archive

def internet_archive(engine):
    parts = [urllib.parse.unquote(p) for p in urllib.parse.urlparse(engine.start_url).path.split("/") if p]
    if len(parts) < 2:
        raise RuntimeError("Use an archive.org/details/<identifier> or /download/<identifier> URL.")
    ident = parts[1]
    sub = "/".join(parts[2:])
    meta = engine.get_json(f"https://archive.org/metadata/{urllib.parse.quote(ident)}")
    if not meta:
        raise RuntimeError(f"archive.org item not found: {ident}")
    if meta.get("is_dark"):
        raise RuntimeError(f"archive.org item {ident} is not publicly available.")
    md = meta.get("metadata", {})
    engine.log(f"Internet Archive: {md.get('title', ident)} ({md.get('mediatype', '?')})")

    if md.get("mediatype") == "collection":
        _ia_collection(engine, ident)
        return

    files = meta.get("files", [])
    thumbs = {}
    for f in files:
        if f.get("format") in ("Thumbnail", "JPEG Thumb", "Item Tile") and f.get("original"):
            thumbs.setdefault(f["original"], f["name"])
    server = f"https://archive.org/download/{urllib.parse.quote(ident)}/"
    item_thumb = f"https://archive.org/services/img/{urllib.parse.quote(ident)}"
    restricted = 0
    for f in files:
        name = f["name"]
        if sub and not (name == sub or name.startswith(sub.rstrip("/") + "/")):
            continue
        if f.get("private") == "true":
            restricted += 1
            continue
        url = server + urllib.parse.quote(name)
        kind = extract.kind_of(name)
        size = int(f.get("size") or 0)
        if name in thumbs:
            thumb = server + urllib.parse.quote(thumbs[name])
        elif kind == "image" and size and size < 4_000_000:
            thumb = url
        elif kind in ("video", "audio", "document"):
            thumb = item_thumb
        else:
            thumb = None
        source = "archive" if f.get("source") == "original" else "archive (derived)"
        engine.add(url, source=source, rel=f"{ident}/{name}", size=size, thumb=thumb,
                   kind=None if kind != "page" else "other", title=f"{name}  [{f.get('format', '')}]")
    if restricted:
        engine.log(f"{restricted} file(s) in this item are restricted (borrow-only) and were skipped.", "warn")


def _ia_collection(engine, ident):
    cursor = None
    while True:
        params = {"q": f"collection:{ident}", "fields": "identifier,title,item_size,mediatype", "count": 1000}
        if cursor:
            params["cursor"] = cursor
        data = engine.get_json("https://archive.org/services/search/v1/scrape", params=params)
        for doc in data.get("items", []):
            item_id = doc["identifier"]
            engine.add(f"https://archive.org/compress/{urllib.parse.quote(item_id)}", name=f"{item_id}.zip",
                       kind="archive", source="archive", rel=f"{ident}/{item_id}.zip",
                       size=int(doc.get("item_size") or 0), title=doc.get("title") or item_id,
                       thumb=f"https://archive.org/services/img/{urllib.parse.quote(item_id)}")
        cursor = data.get("cursor")
        if not cursor:
            break


# ----------------------------------------------------------------------------- Wayback Machine

_WAYBACK_RE = re.compile(r"^https?://web\.archive\.org/web/(\d{0,14})[a-z_]*\*?/(.+)$", re.I)


def wayback(engine):
    m = _WAYBACK_RE.match(engine.start_url)
    if m:
        timestamp, target = m.group(1), m.group(2)
    else:
        timestamp, target = "", engine.start_url
    if not re.match(r"^https?://", target):
        target = "http://" + target.lstrip("/")
    parsed = urllib.parse.urlparse(target)
    path = parsed.path or "/"
    ext = extract.ext_of(target)

    if ext in extract.FILE_EXT:
        url = f"https://web.archive.org/web/{timestamp or '2'}id_/{target}"
        engine.add(url, name=filename_from_url(target), source="wayback",
                   rel=f"{parsed.netloc}{path}", thumb=url if extract.kind_of(target) == "image" else None)
        return

    if not path.endswith("/") and ext in extract.PAGE_EXT and path != "/":
        _wayback_page(engine, timestamp, target)
        return

    engine.log(f"Listing every Wayback Machine capture under {parsed.netloc}{path} (this can take a minute)")
    params = {
        "url": f"{parsed.netloc}{path}", "matchType": "prefix", "output": "json",
        "fl": "timestamp,original,mimetype,length", "filter": "statuscode:200",
        "collapse": "urlkey", "limit": str(engine.opts.max_items),
    }
    if timestamp:
        params["to"] = timestamp
    rows = engine.get_json("https://web.archive.org/cdx/search/cdx", params=params, timeout=180)
    if not rows:
        engine.log("The Wayback Machine has no captures under this URL.", "warn")
        return
    for ts, original, mimetype, length in rows[1:]:
        if mimetype in ("warc/revisit", "unk"):
            mimetype = ""
        o = urllib.parse.urlparse(original)
        name = filename_from_url(original) if not o.path.endswith("/") else "index.html"
        kind = extract.kind_of(original, mimetype)
        if kind == "page" and "." not in name:
            name += ".html"
        folder = urllib.parse.unquote(o.path.rsplit("/", 1)[0]) if "/" in o.path else ""
        url = f"https://web.archive.org/web/{ts}id_/{original}"
        try:
            size = int(length)
        except (TypeError, ValueError):
            size = 0
        engine.add(url, name=name, kind=kind, source=f"wayback {ts[:8]}",
                   rel=f"{o.hostname or o.netloc}{folder}/{name}", size=size,
                   thumb=url if kind == "image" else None, title=original)


def _wayback_page(engine, timestamp, target):
    """An archived page: list every file it references, served from the archive."""
    ts = timestamp or "2"
    page = engine.fetch(f"https://web.archive.org/web/{ts}id_/{target}")
    if page is None:
        return
    engine.log("Archived page: listing the files it references (served from the archive).")
    files, _ = extract.extract(page.text, target)
    parsed = urllib.parse.urlparse(target)
    engine.add(f"https://web.archive.org/web/{ts}id_/{target}", kind="page", source="wayback",
               name=(filename_from_url(target) + ".html") if "." not in filename_from_url(target)
               else filename_from_url(target), rel=f"{parsed.netloc}{parsed.path.rsplit('/', 1)[0]}/"
               f"{filename_from_url(target)}", title="The page itself")
    for f in files:
        if f.get("embed"):
            continue
        original = f["url"]
        kind = extract.kind_of(original)
        if kind in ("code", "page"):
            continue
        o = urllib.parse.urlparse(original)
        url = f"https://web.archive.org/web/{ts}id_/{original}"
        fallback = f"https://web.archive.org/web/{ts}id_/{f['fallback']}" if f.get("fallback") else None
        engine.add(url, name=filename_from_url(original), kind=kind, source="wayback",
                   rel=f"{o.netloc}{urllib.parse.unquote(o.path)}", fallback=fallback,
                   thumb=url if kind == "image" else None, title=f.get("title") or original)


# ----------------------------------------------------------------------------- gallery-dl

_GDL_SKIP = {"directlink", "generic", "recursive", "noop", "test", "ytdl"}


def gallery_dl_available():
    import importlib.util
    return importlib.util.find_spec("gallery_dl") is not None


def gallery_dl_matches(url):
    try:
        from gallery_dl import extractor
    except ImportError:
        return False
    try:
        ex = extractor.find(url)
    except Exception:
        return False
    return ex is not None and getattr(ex, "category", "") not in _GDL_SKIP


def gallery_dl(engine):
    if not gallery_dl_available():
        raise RuntimeError("gallery-dl is not installed: pip install gallery-dl")
    cmd = [sys.executable, "-m", "gallery_dl", "-J", "--range", f"1-{engine.opts.max_items}", engine.start_url]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def watch():
        engine.stop.wait()
        if proc.poll() is None:
            proc.kill()

    threading.Thread(target=watch, daemon=True).start()
    out, err = proc.communicate()
    engine.check_stop()
    try:
        messages = json.loads(out or "[]")
    except ValueError:
        messages = []
    if not messages and err.strip():
        raise RuntimeError("gallery-dl: " + err.strip().splitlines()[-1])
    for msg in messages:
        if not isinstance(msg, list) or len(msg) < 3 or msg[0] != 3:
            continue
        url, kw = msg[1], msg[2] or {}
        method = "http"
        if url.startswith("ytdl:"):
            url, method = url[5:], "ytdlp"
        ext = kw.get("extension") or extract.ext_of(url)
        base = str(kw.get("filename") or filename_from_url(url).rsplit(".", 1)[0])
        name = f"{base}.{ext}" if ext else base
        group = kw.get("user") or kw.get("author") or kw.get("gallery_id") or kw.get("subcategory") or ""
        if isinstance(group, dict):
            group = group.get("name") or group.get("username") or ""
        kind = extract.kind_of(name)
        engine.add(url, name=name, source=f"gallery-dl {kw.get('category', '')}".strip(),
                   rel=f"{kw.get('category', 'gallery')}/{group}/{name}" if group else f"{kw.get('category', 'gallery')}/{name}",
                   kind=kind if kind != "page" else "other", method=method, referer=engine.start_url,
                   thumb=url if kind == "image" else None, title=kw.get("title") or kw.get("description"))


# ----------------------------------------------------------------------------- yt-dlp

_ytdlp_cache = {}
AUDIO_EXTRACTORS = {"Soundcloud", "SoundcloudSet", "SoundcloudUser", "Bandcamp", "BandcampAlbum", "Mixcloud",
                    "Audiomack", "AudiomackAlbum", "Spotify"}


def ytdlp_matches(url):
    """True if yt-dlp has a site-specific (non-generic) extractor for this URL."""
    if url in _ytdlp_cache:
        return _ytdlp_cache[url]
    result = False
    try:
        from yt_dlp.extractor import gen_extractor_classes
        for ie in gen_extractor_classes():
            if ie.ie_key() == "Generic":
                continue
            try:
                if ie.suitable(url) and ie.working():
                    result = True
                    break
            except Exception:
                continue
    except ImportError:
        pass
    _ytdlp_cache[url] = result
    return result


def _best_thumb(info):
    if info.get("thumbnail"):
        return info["thumbnail"]
    thumbs = [t for t in info.get("thumbnails") or [] if t.get("url")]
    if not thumbs:
        return None
    thumbs.sort(key=lambda t: (t.get("preference") or 0, t.get("width") or 0))
    mid = [t for t in thumbs if (t.get("width") or 0) <= 640]
    return (mid or thumbs)[-1]["url"]


def ytdlp(engine, url=None, referer=None):
    try:
        from yt_dlp import YoutubeDL
    except ImportError:
        raise RuntimeError("yt-dlp is not installed: pip install yt-dlp")
    url = url or engine.start_url

    class Log:
        def debug(self, msg):
            pass

        info = warning = debug

        def error(self, msg):
            engine.log(msg.replace("ERROR: ", "yt-dlp: ", 1)[:300], "warn")

    opts = {"quiet": True, "skip_download": True, "extract_flat": "in_playlist", "logger": Log(),
            "playlistend": engine.opts.max_items, "noprogress": True}
    with YoutubeDL(opts) as ydl:
        try:
            info = ydl.extract_info(url, download=False)
        except Exception as exc:
            if referer:  # an embed inside a page; not fatal
                engine.log(f"Embedded player not downloadable: {url}", "dim")
                return
            raise RuntimeError(f"yt-dlp could not read this URL: {str(exc).splitlines()[0][:200]}")
    if not info:
        return
    site = info.get("extractor_key") or info.get("ie_key") or "media"
    entries = info.get("entries")
    if entries is None:
        entries, folder = [info], site
    else:
        folder = f"{site}/{info.get('title') or info.get('id') or 'playlist'}"
    for e in entries:
        if not e:
            continue
        engine.check_stop()
        if e.get("entries") is not None and e.get("_type") == "playlist":
            continue
        e_url = e.get("webpage_url") or e.get("url") or e.get("original_url")
        if not e_url:
            continue
        if not e_url.startswith("http"):
            continue
        title = e.get("title") or e.get("id") or "video"
        ie = e.get("ie_key") or e.get("extractor_key") or site
        kind = "audio" if ie in AUDIO_EXTRACTORS or e.get("vcodec") == "none" else "video"
        engine.add(e_url, name=f"{title} [{e.get('id', '')}]".replace(" []", ""), kind=kind,
                   rel=f"{folder}/{title} [{e.get('id', '')}]", source=f"yt-dlp {ie}", method="ytdlp",
                   thumb=_best_thumb(e), title=title, referer=referer,
                   size=e.get("filesize") or e.get("filesize_approx") or 0)


# ----------------------------------------------------------------------------- PeerTube

def peertube(engine):
    p = urllib.parse.urlparse(engine.start_url)
    root = f"{p.scheme}://{p.netloc}"
    start = 0
    while True:
        data = engine.get_json(f"{root}/api/v1/videos", params={"start": start, "count": 100, "sort": "-publishedAt"})
        videos = data.get("data", [])
        if not videos:
            return
        for v in videos:
            vid = v.get("shortUUID") or v.get("uuid") or str(v.get("id"))
            url = v.get("url") or f"{root}/w/{vid}"
            channel = (v.get("channel") or {}).get("displayName") or "PeerTube"
            title = v.get("name") or vid
            thumb = root + v["thumbnailPath"] if v.get("thumbnailPath") else None
            engine.add(url, name=title, kind="video", source="peertube", method="ytdlp",
                       rel=f"{channel}/{title} [{vid}]", thumb=thumb, title=title)
        start += len(videos)
        if start >= data.get("total", start):
            return


# ----------------------------------------------------------------------------- shared XML helpers

def _lname(tag):
    """Local tag name, lower-cased, with any XML namespace stripped."""
    return tag.rsplit("}", 1)[-1].lower()


def _child_text(el, name):
    for c in list(el):
        if _lname(c.tag) == name and c.text:
            return c.text.strip()
    return ""


def _fetch_xml(engine, url):
    """Return the text of an XML document, transparently decompressing .gz sitemaps."""
    if url.lower().split("?", 1)[0].endswith(".gz"):
        import gzip
        engine.check_stop()
        r = engine.session.get(url, timeout=60)
        r.raise_for_status()
        return gzip.decompress(r.content).decode("utf-8", "replace")
    page = engine.fetch(url)
    return page.text if page else None


def _parse_xml(text):
    import xml.etree.ElementTree as ET
    return ET.fromstring(text.encode("utf-8", "replace"))


# ----------------------------------------------------------------------------- S3 / object storage

def s3(engine):
    """List an S3-style bucket from its ListBucketResult XML (handles pagination)."""
    base = engine.start_url.split("#", 1)[0]
    p = urllib.parse.urlparse(base)
    query = dict(urllib.parse.parse_qsl(p.query))
    prefix = query.get("prefix", "")
    endpoint = urllib.parse.urlunparse((p.scheme, p.netloc, p.path, "", "", ""))
    if not endpoint.endswith("/"):
        endpoint += "/"

    token = marker = None
    bucket = ""
    total = 0
    while True:
        params = {}
        if prefix:
            params["prefix"] = prefix
        if token:
            params["list-type"] = "2"
            params["continuation-token"] = token
        elif marker:
            params["marker"] = marker
        req = endpoint + ("?" + urllib.parse.urlencode(params) if params else "")
        text = _fetch_xml(engine, req)
        if text is None:
            return
        root = _parse_xml(text)
        if _lname(root.tag) != "listbucketresult":
            raise RuntimeError("Not an S3 bucket listing (no ListBucketResult). The bucket may block listing.")
        bucket = bucket or _child_text(root, "name") or p.netloc.split(".")[0]
        last_key = truncated = None
        next_token = None
        for el in root:
            tag = _lname(el.tag)
            if tag == "contents":
                key = _child_text(el, "key")
                if not key or key.endswith("/"):
                    continue
                last_key = key
                try:
                    size = int(_child_text(el, "size") or 0)
                except ValueError:
                    size = 0
                url = endpoint + urllib.parse.quote(key)
                kind = extract.kind_of(key)
                engine.add(url, source="s3", rel=f"{bucket}/{key}", size=size,
                           kind=None if kind != "page" else "other",
                           thumb=url if kind == "image" and size and size < 4_000_000 else None)
                total += 1
            elif tag == "istruncated":
                truncated = (el.text or "").strip().lower() == "true"
            elif tag == "nextcontinuationtoken":
                next_token = (el.text or "").strip()
            elif tag == "nextmarker":
                marker = (el.text or "").strip()
        engine.log(f"S3 bucket {bucket}: {total} file(s) so far")
        if next_token:
            token, marker = next_token, None
        elif truncated and (marker or last_key):
            token, marker = None, (marker or last_key)
        else:
            return


# ----------------------------------------------------------------------------- sitemaps

def sitemap(engine, url=None, _depth=0):
    """Walk a sitemap (or sitemap index): list file URLs, and page URLs when saving page text."""
    url = url or engine.start_url
    if url in engine._visited or _depth > 4:
        return
    engine._visited.add(url)
    engine.emit({"status": "scan", "url": url})
    text = _fetch_xml(engine, url)
    if text is None:
        return
    root = _parse_xml(text)
    tag = _lname(root.tag)
    if tag == "sitemapindex":
        children = [_child_text(sm, "loc") for sm in root if _lname(sm.tag) == "sitemap"]
        engine.log(f"Sitemap index: {len(children)} sitemap(s)")
        for loc in children:
            if loc:
                sitemap(engine, loc, _depth + 1)
        return

    pages = 0
    for entry in root:
        if _lname(entry.tag) != "url":
            continue
        loc = _child_text(entry, "loc")
        if not loc:
            continue
        # <image:loc>, <video:content_loc>/<video:player_loc> point at media files.
        for sub in entry:
            name = _lname(sub.tag)
            if name in ("image", "video"):
                for media in (_child_text(sub, "loc"), _child_text(sub, "content_loc"),
                              _child_text(sub, "player_loc"), _child_text(sub, "thumbnail_loc")):
                    if media:
                        k = extract.kind_of(media)
                        engine.add(media, source="sitemap", kind=None if k != "page" else "other",
                                   thumb=media if k == "image" else None)
        kind = extract.kind_of(loc)
        if kind not in ("page", "code"):
            engine.add(loc, source="sitemap", kind=kind, thumb=loc if kind == "image" else None)
        elif engine.opts.save_pages:
            _add_sitemap_page(engine, loc)
            pages += 1
    if pages:
        engine.log(f"{pages} page(s) queued from {url}")


def _add_sitemap_page(engine, loc):
    fmt = engine.opts.save_pages
    ext = {"text": "txt", "md": "md", "html": "html"}.get(fmt, "txt")
    pr = urllib.parse.urlparse(loc)
    slug = urllib.parse.unquote(pr.path).strip("/") or pr.netloc
    folder = slug.rsplit("/", 1)[0] if "/" in slug else ""
    stem = slug.rsplit("/", 1)[-1] or pr.netloc
    rel = "/".join(part for part in (pr.netloc, folder, f"{stem}.{ext}") if part)
    engine.add(loc, kind="page", rel=rel, source=pr.netloc, method="page")


# ----------------------------------------------------------------------------- RSS / Atom feeds

def feed(engine):
    """List enclosures, media and item pages from an RSS or Atom feed (podcasts, blog media)."""
    text = _fetch_xml(engine, engine.start_url)
    if text is None:
        return
    root = _parse_xml(text)
    channel = next((c for c in root if _lname(c.tag) == "channel"), root)
    feed_title = _child_text(channel, "title") or _child_text(root, "title") or "feed"
    folder = extract._safe_name(feed_title)[:80] if hasattr(extract, "_safe_name") else feed_title
    items = [e for e in root.iter() if _lname(e.tag) in ("item", "entry")]
    engine.log(f"Feed '{feed_title}': {len(items)} item(s)")

    for it in items:
        title = _child_text(it, "title") or "item"
        page_link = ""
        files = []
        for ch in it.iter():
            name = _lname(ch.tag)
            if name == "enclosure":
                u = ch.get("url") or ch.get("href")
                if u:
                    files.append((u, ch.get("type", ""), ch.get("length")))
            elif name == "content" and ch.get("url"):          # media:content
                files.append((ch.get("url"), ch.get("type", ""), ch.get("fileSize")))
            elif name == "link":
                rel = (ch.get("rel") or "").lower()
                href = ch.get("href")
                if rel == "enclosure" and href:
                    files.append((href, ch.get("type", ""), ch.get("length")))
                elif href and rel in ("", "alternate") and not page_link:
                    page_link = href
            elif name == "link" and ch.text and not page_link:  # RSS <link>text</link>
                page_link = ch.text.strip()
        if not page_link:
            page_link = _child_text(it, "link")

        added = set()
        for u, ctype, length in files:
            if not u or u in added:
                continue
            added.add(u)
            try:
                size = int(length)
            except (TypeError, ValueError):
                size = 0
            kind = extract.kind_of(u, ctype)
            fname = filename_from_url(u)
            if "." not in fname:
                fname = extract._safe_name(title)[:100]
            engine.add(u, name=fname, source=f"feed/{folder}", rel=f"{folder}/{fname}", size=size,
                       kind=None if kind != "page" else "other", title=title, referer=engine.start_url,
                       thumb=u if kind == "image" else None)
        if not files and page_link:
            if engine.opts.save_pages:
                _add_sitemap_page(engine, page_link)
            else:
                import sources as _self
                if _self.ytdlp_matches(page_link):
                    ytdlp(engine, page_link, referer=engine.start_url)


# ----------------------------------------------------------------------------- GitLab

def _gl(engine, api, path, params=None):
    token = os.environ.get("GITLAB_TOKEN") or resolve_cfg("GITLAB_TOKEN", "")
    headers = {"PRIVATE-TOKEN": token} if token else {}
    engine.check_stop()
    r = engine.session.get(api + path, params=params, headers=headers, timeout=60)
    if r.status_code in (401, 403):
        raise RuntimeError("GitLab: authentication required. Set the GITLAB_TOKEN environment variable.")
    if r.status_code == 404:
        raise RuntimeError(f"GitLab: not found or private: {path}")
    r.raise_for_status()
    return r.json()


def gitlab(engine):
    p = urllib.parse.urlparse(engine.start_url)
    api = f"{p.scheme}://{p.netloc}/api/v4"
    web_base = f"{p.scheme}://{p.netloc}"
    if "/-/" in p.path:
        left, right = p.path.split("/-/", 1)
        full = left.strip("/")
        rparts = [urllib.parse.unquote(x) for x in right.strip("/").split("/") if x]
    else:
        full = p.path.strip("/")
        rparts = []
    if not full:
        raise RuntimeError("Enter a GitLab project URL, e.g. https://gitlab.com/group/project")

    info = _gl(engine, api, f"/projects/{urllib.parse.quote(full, safe='')}")
    pid = info["id"]
    ref = info.get("default_branch") or "main"
    web = info.get("web_url") or f"{web_base}/{full}"
    name = info.get("path") or full.rsplit("/", 1)[-1]
    engine.log(f"GitLab project {full} (default branch {ref})")

    if rparts[:1] == ["releases"]:
        _gl_releases(engine, api, pid, name)
        return

    path_prefix = ""
    if rparts[:1] in (["tree"], ["blob"], ["raw"]) and len(rparts) > 1:
        ref = rparts[1]
        path_prefix = "/".join(rparts[2:])
        if rparts[0] in ("blob", "raw"):
            raw = f"{web}/-/raw/{ref}/{urllib.parse.quote(path_prefix)}"
            k = extract.kind_of(path_prefix)
            engine.add(raw, source="gitlab", rel=f"{name}/{path_prefix}",
                       thumb=raw if k == "image" else None)
            return

    if not path_prefix:
        engine.add(f"{web}/-/archive/{ref}/{name}-{ref}.zip", name=f"{name}-{ref}.zip", kind="archive",
                   source="gitlab", rel=f"{name}-{ref}.zip", title=f"Source code ({ref}) as zip")
        try:
            _gl_releases(engine, api, pid, name)
        except RuntimeError as exc:
            engine.log(str(exc), "warn")

    page = 1
    while True:
        params = {"recursive": "true", "per_page": 100, "page": page, "ref": ref}
        if path_prefix:
            params["path"] = path_prefix
        tree = _gl(engine, api, f"/projects/{pid}/repository/tree", params)
        if not tree:
            break
        for entry in tree:
            if entry.get("type") != "blob":
                continue
            fpath = entry["path"]
            raw = f"{web}/-/raw/{ref}/{urllib.parse.quote(fpath)}"
            kind = extract.kind_of(fpath)
            engine.add(raw, source="gitlab", rel=f"{name}/{fpath}",
                       kind=None if kind != "page" else "other", thumb=raw if kind == "image" else None)
        if len(tree) < 100:
            break
        page += 1


def _gl_releases(engine, api, pid, name):
    releases = _gl(engine, api, f"/projects/{pid}/releases", {"per_page": 100})
    for rel in releases:
        tag = rel.get("tag_name") or "release"
        assets = rel.get("assets", {}) or {}
        for link in assets.get("links", []) or []:
            if link.get("url"):
                fname = link.get("name") or filename_from_url(link["url"])
                engine.add(link["url"], name=fname, source="gitlab",
                           rel=f"{name}/releases/{tag}/{fname}", title=f"{tag}: {fname}")
        for src in assets.get("sources", []) or []:
            if src.get("url"):
                fname = f"{name}-{tag}.{src.get('format', 'zip')}"
                engine.add(src["url"], name=fname, kind="archive", source="gitlab",
                           rel=f"{name}/releases/{tag}/{fname}", title=f"{tag} source ({src.get('format')})")


__all__ = ["github", "internet_archive", "wayback", "gallery_dl", "ytdlp", "peertube",
           "s3", "sitemap", "feed", "gitlab",
           "gallery_dl_matches", "ytdlp_matches", "Stopped"]
