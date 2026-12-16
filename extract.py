"""
Find every downloadable file referenced by an HTML page.

Looks well beyond plain <a href> links, so that media hidden behind lazy
loading, blurred placeholders and image-resizing wrappers is still found at
full size:

  * <img>/<source>/<video>/<audio>/<embed>/<object>/<iframe> sources
  * lazy-load attributes (data-src, data-original, data-full, data-zoom-image, ...)
  * the largest candidate in every srcset
  * CSS background images in style attributes and <style> blocks
  * Open Graph / Twitter / schema.org meta tags and JSON-LD
  * <noscript> fallbacks
  * URLs inside inline scripts and JSON state (including escaped "https:\\/\\/...")
  * any attribute whose value looks like a media file URL

Image proxy wrappers (Next.js /_next/image, Cloudflare /cdn-cgi/image, Nuxt
/_ipx, ?url= proxies) are unwrapped to the original file, and resized variants
(WordPress -300x200.jpg, Shopify _300x300.jpg, ?w=300 query strings) are
upgraded to the original with the resized URL kept as a fallback.
"""

import json
import re
import urllib.parse

from bs4 import BeautifulSoup

IMAGE_EXT = {"jpg", "jpeg", "png", "gif", "webp", "avif", "bmp", "tif", "tiff", "svg", "ico", "heic", "heif", "jxl"}
VIDEO_EXT = {"mp4", "mkv", "webm", "mov", "avi", "m4v", "flv", "wmv", "mpg", "mpeg", "3gp", "ts", "m3u8", "mpd", "ogv"}
AUDIO_EXT = {"mp3", "m4a", "aac", "flac", "wav", "ogg", "oga", "opus", "wma", "mid", "midi"}
DOC_EXT = {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "odp", "rtf", "txt", "csv",
           "epub", "mobi", "djvu", "md", "rst", "tex", "ps", "xps", "srt", "vtt"}
ARCHIVE_EXT = {"zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz", "zst", "iso", "img", "dmg", "apk",
               "exe", "msi", "deb", "rpm", "appimage", "jar", "whl", "torrent", "bin"}
CODE_EXT = {"js", "mjs", "css", "json", "xml", "py", "c", "cpp", "h", "java", "go", "rs", "rb", "sh",
            "ps1", "yml", "yaml", "toml", "ini", "sql", "wasm", "ttf", "otf", "woff", "woff2", "eot"}
PAGE_EXT = {"", "html", "htm", "xhtml", "php", "asp", "aspx", "jsp", "cgi", "shtml", "cfm"}

FILE_EXT = IMAGE_EXT | VIDEO_EXT | AUDIO_EXT | DOC_EXT | ARCHIVE_EXT | CODE_EXT

KINDS = ("image", "video", "audio", "document", "archive", "code", "page", "other")

LAZY_ATTRS = (
    "src", "data-src", "data-original", "data-lazy-src", "data-lazy", "data-url", "data-href",
    "data-full", "data-fullsrc", "data-full-src", "data-full-url", "data-large", "data-large-file",
    "data-orig-file", "data-original-src", "data-hires", "data-hi-res", "data-highres", "data-zoom",
    "data-zoom-image", "data-zoom-src", "data-big", "data-bg", "data-background", "data-background-image",
    "data-image", "data-img", "data-poster", "data-video", "data-video-src", "data-mp4", "data-file",
    "data-download", "data-echo", "data-flickity-lazyload", "data-pin-media", "data-lightbox",
    "data-fancybox", "data-srcset", "data-lazy-srcset", "srcset", "poster", "href", "data", "content",
)

_EXT_RE = "|".join(sorted(FILE_EXT, key=len, reverse=True))
MEDIA_URL_RE = re.compile(
    r"""(?:https?:)?//[^\s"'<>()\\]+?\.(?:%s)(?:\?[^\s"'<>()\\]*)?(?=["'\s<>()\\,]|$)"""
    r"""|(?<=["'(])/[^\s"'<>()\\]+?\.(?:%s)(?:\?[^\s"'<>()\\]*)?(?=["')])""" % (_EXT_RE, _EXT_RE),
    re.IGNORECASE)
CSS_URL_RE = re.compile(r"""url\(\s*['"]?([^'")]+?)['"]?\s*\)""", re.IGNORECASE)
WP_SIZE_RE = re.compile(r"-\d{2,5}x\d{2,5}(?=\.(?:jpe?g|png|gif|webp|avif)$)", re.IGNORECASE)
SHOPIFY_SIZE_RE = re.compile(r"_(?:\d{2,5}x\d{0,5}|\d{0,5}x\d{2,5}|pico|icon|thumb|small|compact|medium|large|grande)"
                             r"(?:@\dx)?(?=\.(?:jpe?g|png|gif|webp)$)", re.IGNORECASE)
MEDIAWIKI_THUMB_RE = re.compile(r"^(.*?)/thumb(/[0-9a-f]/[0-9a-f]{2}/[^/]+)/[^/]*\d+px-[^/]+$")
MEDIAWIKI_PAGE_RE = re.compile(r"/wiki/[^/:]+:[^/]+$|[?&]title=[^&:]+:", re.I)
RESIZE_PARAMS = {"w", "h", "width", "height", "resize", "fit", "crop", "quality", "q", "auto", "dpr",
                 "size", "sz", "scale", "blur", "fm", "format", "ar", "strip"}


def ext_of(url):
    path = urllib.parse.urlparse(url).path
    name = urllib.parse.unquote(path.rsplit("/", 1)[-1])
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def kind_of(url, mimetype=""):
    ext = ext_of(url)
    if ext in IMAGE_EXT:
        return "image"
    if ext in VIDEO_EXT:
        return "video"
    if ext in AUDIO_EXT:
        return "audio"
    if ext in DOC_EXT:
        return "document"
    if ext in ARCHIVE_EXT:
        return "archive"
    if ext in CODE_EXT:
        return "code"
    mt = (mimetype or "").lower()
    for prefix, kind in (("image/", "image"), ("video/", "video"), ("audio/", "audio")):
        if mt.startswith(prefix):
            return kind
    if "pdf" in mt or "msword" in mt or "officedocument" in mt or mt.startswith("text/plain"):
        return "document"
    if "zip" in mt or "compressed" in mt or "x-tar" in mt or "octet-stream" in mt:
        return "archive" if mt != "application/octet-stream" else "other"
    if "html" in mt:
        return "page"
    if ext in PAGE_EXT:
        return "page"
    return "other"


def unwrap(url):
    """Return (best_url, fallback_url_or_None) for a possibly wrapped/resized URL."""
    parsed = urllib.parse.urlparse(url)
    path = parsed.path
    query = urllib.parse.parse_qs(parsed.query)

    # Next.js / Vercel / generic proxies: ?url=<original>
    for key in ("url", "src", "image", "img", "u", "file"):
        if key in query:
            inner = query[key][0]
            if inner.startswith(("http://", "https://", "/", "//")) and (
                    ext_of(inner) in FILE_EXT or "/_next/image" in path or "/_vercel/image" in path
                    or "image" in path.lower() or "proxy" in path.lower()):
                return urllib.parse.urljoin(url, inner), url

    # MediaWiki (Wikipedia, Wikimedia Commons, Fandom, ...): /thumb/a/ab/Name.jpg/250px-Name.jpg -> /a/ab/Name.jpg
    m = MEDIAWIKI_THUMB_RE.search(path)
    if m:
        return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, m.group(1) + m.group(2), "", "", "")), url

    # Cloudflare Images / Nuxt IPX: /cdn-cgi/image/<options>/<path>, /_ipx/<options>/<path>
    for marker in ("/cdn-cgi/image/", "/_ipx/"):
        if marker in path:
            rest = path.split(marker, 1)[1].split("/", 1)
            if len(rest) == 2:
                inner = rest[1]
                if inner.startswith(("http:/", "https:/")):
                    inner = re.sub(r"^(https?):/+", r"\1://", inner)
                    return inner, url
                return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, "/" + inner, "", "", "")), url

    ext = ext_of(url)
    if ext not in IMAGE_EXT:
        # Extension-less image CDNs (imgix, Unsplash, Contentful): strip resize parameters
        # when at least two of them are present.
        if ext == "" and len(set(query) & RESIZE_PARAMS) >= 2:
            kept = [(k, v) for k, vs in query.items() for v in vs if k.lower() not in RESIZE_PARAMS]
            return urllib.parse.urlunparse(parsed._replace(query=urllib.parse.urlencode(kept))), url
        return url, None

    # WordPress / Shopify resized copies
    for pattern in (WP_SIZE_RE, SHOPIFY_SIZE_RE):
        if pattern.search(path):
            new_path = pattern.sub("", path)
            return urllib.parse.urlunparse(parsed._replace(path=new_path)), url

    # Resize query parameters on CDNs (imgix, Contentful, Sanity, WordPress Photon, ...)
    if query and set(query) & RESIZE_PARAMS:
        kept = [(k, v) for k, vs in query.items() for v in vs if k.lower() not in RESIZE_PARAMS]
        return urllib.parse.urlunparse(parsed._replace(query=urllib.parse.urlencode(kept))), url
    return url, None


def _largest_srcset(value):
    best, best_score = None, -1.0
    for candidate in value.split(","):
        parts = candidate.strip().split()
        if not parts:
            continue
        score = 1.0
        if len(parts) > 1:
            try:
                score = float(parts[1].rstrip("wxWX"))
            except ValueError:
                pass
        if score > best_score:
            best, best_score = parts[0], score
    return best


def _walk_json(obj, out):
    if isinstance(obj, dict):
        for key, value in obj.items():
            if isinstance(value, str) and key in ("contentUrl", "embedUrl", "thumbnailUrl", "url", "image",
                                                   "logo", "src", "file", "downloadUrl"):
                out.append(value)
            else:
                _walk_json(value, out)
    elif isinstance(obj, list):
        for value in obj:
            _walk_json(value, out)


def extract(html, page_url):
    """Return (files, pages).

    files: list of dicts {url, fallback, thumb, title} for downloadable files
    pages: list of same-document links that look like HTML pages (for crawling)
    """
    soup = BeautifulSoup(html, "html.parser")
    base = soup.find("base", href=True)
    base_url = urllib.parse.urljoin(page_url, base["href"]) if base else page_url

    files, pages, embeds = {}, [], []
    seen_pages = set()

    def absolute(raw):
        raw = (raw or "").strip().replace("\\/", "/").replace("\\u002F", "/").replace("&amp;", "&")
        if not raw or raw.startswith(("#", "javascript:", "mailto:", "data:", "tel:", "blob:", "about:")):
            return None
        url = urllib.parse.urljoin(base_url, raw).split("#", 1)[0]
        return url if url.startswith(("http://", "https://")) else None

    def add_file(raw, thumb=None, title=None, force=False):
        url = absolute(raw)
        if not url:
            return
        if not force and ext_of(url) in PAGE_EXT:
            return
        best, fallback = unwrap(url)
        entry = files.get(best)
        if entry is None:
            files[best] = {"url": best, "fallback": fallback, "thumb": thumb or (url if fallback else None),
                           "title": title}
        else:
            entry["thumb"] = entry["thumb"] or thumb
            entry["title"] = entry["title"] or title

    def add_page(raw):
        url = absolute(raw)
        if url and url not in seen_pages and ext_of(url) in PAGE_EXT:
            seen_pages.add(url)
            pages.append(url)

    for el in soup.find_all(True):
        tag = el.name
        attrs = el.attrs
        title = attrs.get("alt") or attrs.get("title")
        title = title if isinstance(title, str) else None

        if tag in ("a", "area"):
            href = attrs.get("href")
            if isinstance(href, str):
                if MEDIAWIKI_PAGE_RE.search(href):
                    pass  # MediaWiki "File:x.jpg" description page; its <img> is picked up below
                elif ext_of(absolute(href) or "") in FILE_EXT:
                    inner = el.find("img")
                    thumb = absolute(inner.get("src")) if inner and isinstance(inner.get("src"), str) else None
                    add_file(href, thumb=thumb, title=title or el.get_text(" ", strip=True)[:120] or None)
                else:
                    add_page(href)
        elif tag == "iframe" and isinstance(attrs.get("src"), str):
            url = absolute(attrs["src"])
            if url:
                embeds.append(url)
        elif tag == "meta":
            prop = (attrs.get("property") or attrs.get("name") or attrs.get("itemprop") or "")
            if isinstance(prop, str) and re.match(r"(og:(image|video|audio)|twitter:(image|player:stream)|"
                                                  r"contentUrl|thumbnailUrl|image)", prop, re.I):
                if isinstance(attrs.get("content"), str):
                    add_file(attrs["content"], force=True)
            continue
        elif tag == "link":
            rel = " ".join(attrs.get("rel") or []).lower()
            if any(r in rel for r in ("image_src", "preload", "enclosure", "alternate")) and \
                    isinstance(attrs.get("href"), str) and ext_of(attrs["href"]) in FILE_EXT:
                add_file(attrs["href"])
            continue
        elif tag == "script":
            text = el.string or ""
            if attrs.get("type") == "application/ld+json":
                try:
                    found = []
                    _walk_json(json.loads(text), found)
                    for value in found:
                        if ext_of(value) in FILE_EXT:
                            add_file(value)
                except ValueError:
                    pass
            for match in MEDIA_URL_RE.finditer(text.replace("\\/", "/").replace("\\u002F", "/")):
                add_file(match.group(0))
            if isinstance(attrs.get("src"), str):
                add_file(attrs["src"])
            continue
        elif tag == "style":
            for match in CSS_URL_RE.finditer(el.string or ""):
                add_file(match.group(1))
            continue
        elif tag == "noscript":
            inner_html = el.decode_contents()
            if "<" in inner_html:
                sub_files, _ = extract(inner_html, base_url)
                for f in sub_files:
                    add_file(f["url"], thumb=f["thumb"], title=f["title"])

        poster = attrs.get("poster") if tag == "video" else None

        for attr in LAZY_ATTRS:
            value = attrs.get(attr)
            if not isinstance(value, str) or not value.strip():
                continue
            if attr in ("href", "content", "data") and tag not in ("object", "link"):
                continue
            if "srcset" in attr:
                value = _largest_srcset(value)
                if not value:
                    continue
            if tag in ("img", "source", "video", "audio", "track", "embed", "object", "picture", "image"):
                add_file(value, thumb=absolute(poster) if poster else None, title=title, force=True)
            elif ext_of(absolute(value) or "") in FILE_EXT:
                add_file(value, title=title)

        # Inline CSS background images and any attribute that looks like a media URL
        style = attrs.get("style")
        if isinstance(style, str) and "url(" in style:
            for match in CSS_URL_RE.finditer(style):
                add_file(match.group(1), title=title)
        for attr, value in attrs.items():
            if attr in LAZY_ATTRS or not isinstance(value, str) or len(value) > 2000:
                continue
            if "." in value and ("/" in value or value.count(".") == 1):
                candidate = absolute(value) if not value.startswith(("{", "[")) else None
                if candidate and ext_of(candidate) in (IMAGE_EXT | VIDEO_EXT | AUDIO_EXT | DOC_EXT | ARCHIVE_EXT):
                    add_file(value, title=title)
            elif value.startswith(("{", "[")):
                for match in MEDIA_URL_RE.finditer(value.replace("&quot;", '"')):
                    add_file(match.group(0))

    result = list(files.values())
    for embed in embeds:
        result.append({"url": embed, "fallback": None, "thumb": None, "title": None, "embed": True})
    return result, pages


# ---------------------------------------------------------------------- readable page text

_STRIP_TAGS = ("script", "style", "noscript", "nav", "header", "footer", "aside", "form",
               "button", "svg", "iframe", "input", "select", "label")
_BLOCK_TAGS = ("h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "blockquote", "pre", "figcaption")


def _text_weight(el):
    return sum(len(p.get_text(" ", strip=True)) for p in el.find_all("p", recursive=True))


def readable(html, page_url="", fmt="text"):
    """Pull the main readable content out of an HTML page.

    Returns (title, body). `fmt` is "text" (plain) or "md" (light Markdown).
    Boilerplate (nav, header, footer, scripts, …) is removed and the densest
    text container is kept, so article and essay bodies come out clean.
    """
    soup = BeautifulSoup(html, "html.parser")
    title = ""
    if soup.title and soup.title.string:
        title = soup.title.string.strip()
    h1 = soup.find("h1")
    if h1 and h1.get_text(strip=True):
        title = h1.get_text(" ", strip=True)

    for tag in soup(list(_STRIP_TAGS)):
        tag.decompose()
    for el in soup.find_all(attrs={"hidden": True}):
        el.decompose()

    # Pick the container with the most paragraph text: <article>/<main> if present, else the best block.
    root = soup.find("article") or soup.find("main")
    if root is None or _text_weight(root) < 200:
        candidates = soup.find_all(["div", "section", "article", "main"])
        best = max(candidates, key=_text_weight, default=None)
        if best is not None and _text_weight(best) >= _text_weight(root or soup.body or soup):
            root = best
    root = root or soup.body or soup

    lines, seen = [], set()
    for el in root.find_all(_BLOCK_TAGS):
        text = el.get_text(" ", strip=True)
        if not text or len(text) < 2:
            continue
        key = text[:120]
        if key in seen:
            continue
        seen.add(key)
        if fmt == "md":
            if el.name in ("h1", "h2", "h3", "h4", "h5", "h6"):
                text = "#" * int(el.name[1]) + " " + text
            elif el.name == "li":
                text = "- " + text
            elif el.name == "blockquote":
                text = "> " + text
        lines.append(text)

    body = "\n\n".join(lines).strip()
    if fmt == "md" and title:
        body = f"# {title}\n\n" + body if not body.startswith("# ") else body
    return title, body
