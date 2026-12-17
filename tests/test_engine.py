"""Offline tests: a local HTTP server imitates several kinds of sites."""

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests  # noqa: E402

from engine import Engine, Options, looks_like_listing  # noqa: E402
import extract  # noqa: E402

FILE_BODY = b"x" * 5000
BIG_BODY = bytes((i * 7 + i // 251) % 256 for i in range(20 * 1024 * 1024 + 12345))
SERVER_LOG = {"ranges": [], "active": 0, "max_active": 0}
_log_lock = threading.Lock()

APACHE = """<html><head><title>Index of /apache/</title></head><body><h1>Index of /apache/</h1>
<a href="?C=N;O=D">Name</a> <a href="/">Parent Directory</a>
<a href="talk%201.mp4">talk 1.mp4</a> <a href="notes.txt">notes.txt</a> <a href="sub/">sub/</a></body></html>"""
APACHE_SUB = """<html><head><title>Index of /apache/sub/</title></head><body><h1>Index of /apache/sub/</h1>
<a href="/apache/">Parent Directory</a> <a href="deep.pdf">deep.pdf</a></body></html>"""

# IIS uses absolute paths and no "Index of" text.
IIS = """<html><head><title>localhost - /iis/</title></head><body><H1>localhost - /iis/</H1><hr>
<pre><A HREF="/">[To Parent Directory]</A><br><br>
<A HREF="/iis/a.pdf">a.pdf</A><br><A HREF="/iis/Docs/">Docs</A><br></pre></body></html>"""
IIS_DOCS = """<html><body><pre><A HREF="/iis/">[To Parent Directory]</A><br>
<A HREF="/iis/Docs/b.pdf">b.pdf</A></pre></body></html>"""

# Python http.server
PYSERVER = """<html><head><title>Directory listing for /py/</title></head><body>
<h1>Directory listing for /py/</h1><ul><li><a href="c.mp4">c.mp4</a></li></ul></body></html>"""

# A normal web page: files in <video>, <source>, <a>, external host, and a sub page.
PAGE = """<html><head><title>Conference talks</title></head><body>
<video src="/media/v1.mp4"></video><video><source src="media/v2.mp4" type="video/mp4"></video>
<a href="/files/slides.pdf">Slides</a> <a href="/talks/more.html">More talks</a>
<a href="https://example.invalid/elsewhere.pdf">ext</a></body></html>"""
MORE = """<html><body><a href="/files/extra.pdf">extra</a></body></html>"""

NGINX_JSON = [
    {"name": "j.mp4", "type": "file", "size": 5000},
    {"name": "inner", "type": "directory"},
]
NGINX_JSON_INNER = [{"name": "k.pdf", "type": "file"}]

TRICKY = """<html><head><title>Gallery</title>
<meta property="og:image" content="/img/og.jpg"></head><body>
<img class="blur" src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" data-src="/img/full1.jpg" style="filter:blur(20px)">
<img src="/_next/image?url=%2Fimg%2Fnext.png&w=64&q=10" alt="next">
<img src="/wp-content/uploads/photo-300x200.jpg">
<img src="/img/onlysmall-300x200.jpg">
<div style="background-image:url('/img/bg.webp')"></div>
<noscript><img src="/img/nos.jpg"></noscript>
<script>window.__STATE__={"hero":"\\/img\\/state.avif"}</script>
<picture><source srcset="/img/s-480.jpg 480w, /img/s-1600.jpg 1600w"></picture>
<span data-pin-media="/img/pin.jpg"></span>
<div data-custom-zoom="/img/custom.png"></div>
<a href="/page/other.html">a page, not a file</a>
</body></html>"""
MISSING = {"/img/onlysmall.jpg"}

ARTICLE = """<html><head><title>My Story | Blog</title></head><body>
<nav><a href="/">Home</a> <a href="/about">About</a></nav>
<header>Site banner</header>
<article><h1>My Story</h1>
<p>The first paragraph has real content worth keeping and reading.</p>
<p>The second paragraph continues the narrative with more detail.</p>
<ul><li>A listed point</li></ul></article>
<footer>Copyright 2026</footer>
<script>var x=1;</script></body></html>"""

ROUTES = {
    "/apache/": APACHE, "/apache/sub/": APACHE_SUB,
    "/iis/": IIS, "/iis/Docs/": IIS_DOCS,
    "/py/": PYSERVER,
    "/page/talks.html": PAGE, "/tricky/": TRICKY, "/article/post.html": ARTICLE, "/talks/more.html": MORE, "/page/more.html": MORE,
}
JSON_ROUTES = {"/json/": NGINX_JSON, "/json/inner/": NGINX_JSON_INNER}

S3_XML = """<?xml version="1.0" encoding="UTF-8"?>
<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
<Name>mybucket</Name><IsTruncated>false</IsTruncated>
<Contents><Key>a.jpg</Key><Size>5000</Size></Contents>
<Contents><Key>docs/b.pdf</Key><Size>5000</Size></Contents>
<Contents><Key>folder/</Key><Size>0</Size></Contents>
</ListBucketResult>"""

SITEMAP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
        xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">
<url><loc>__BASE__/page/talks.html</loc>
  <image:image><image:loc>__BASE__/pics/photo.jpg</image:loc></image:image></url>
<url><loc>__BASE__/files/doc.pdf</loc></url>
</urlset>"""

SITEMAP_INDEX = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>__BASE__/child-sitemap.xml</loc></sitemap>
</sitemapindex>"""

FEED_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">
<channel><title>My Podcast</title>
<item><title>Ep 1</title><enclosure url="__BASE__/audio/ep1.mp3" type="audio/mpeg" length="5000"/></item>
<item><title>Pic post</title><media:content url="__BASE__/pics/cover.jpg" type="image/jpeg"/></item>
<item><title>Text only</title><link>__BASE__/page/talks.html</link></item>
</channel></rss>"""

XML_ROUTES = {"/bucket/": S3_XML, "/sitemap.xml": SITEMAP_XML,
              "/sitemap_index.xml": SITEMAP_INDEX, "/child-sitemap.xml": SITEMAP_XML,
              "/feed.xml": FEED_XML}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path.startswith(("/big/", "/norange/", "/slow/")):
            return self.serve_special(path)
        if path in XML_ROUTES:
            body = XML_ROUTES[path].replace("__BASE__", "http://" + self.headers.get("Host", "")).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/xml")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path + "/" in ROUTES or path + "/" in JSON_ROUTES:
            self.send_response(301)
            self.send_header("Location", path + "/")
            self.end_headers()
            return
        if path in JSON_ROUTES:
            body, ctype = json.dumps(JSON_ROUTES[path]).encode(), "application/json"
        elif path in ROUTES:
            body, ctype = ROUTES[path].encode(), "text/html"
        elif path in MISSING:
            self.send_error(404)
            return
        elif "." in path.rsplit("/", 1)[-1]:
            body, ctype = FILE_BODY, "application/octet-stream"
            rng = self.headers.get("Range")
            if rng:
                start = int(rng.split("=")[1].split("-")[0])
                self.send_response(206)
                self.send_header("Content-Length", str(len(body) - start))
                self.send_header("Content-Type", ctype)
                self.end_headers()
                self.wfile.write(body[start:])
                return
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _serve_special(self, path):
    with _log_lock:
        SERVER_LOG["active"] += 1
        SERVER_LOG["max_active"] = max(SERVER_LOG["max_active"], SERVER_LOG["active"])
    try:
        if path.startswith("/slow/"):
            import time
            time.sleep(0.4)
            body = FILE_BODY
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = BIG_BODY
        rng = self.headers.get("Range")
        if rng and path.startswith("/big/"):
            start_s, end_s = rng.split("=")[1].split("-")
            start, end = int(start_s), int(end_s) if end_s else len(body) - 1
            with _log_lock:
                SERVER_LOG["ranges"].append((start, end))
            chunk = body[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
            self.send_header("Content-Length", str(len(chunk)))
            self.end_headers()
            try:
                for i in range(0, len(chunk), 65536):
                    self.wfile.write(chunk[i:i + 65536])
                    if "throttled" in path:
                        import time
                        time.sleep(0.01)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass
    finally:
        with _log_lock:
            SERVER_LOG["active"] -= 1


Handler.serve_special = _serve_special


class EngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def discover(self, path, **kw):
        kw.setdefault("auto_render", False)
        out = tempfile.mkdtemp()
        events = []
        engine = Engine(Options(url=self.base + path, output_dir=out, delay=0, **kw),
                        session=requests.Session(), log=events.append)
        items = engine.discover()
        modes = [e["text"] for e in events if e.get("status") == "log" and e["text"].startswith("Site type:")]
        return engine, items, modes, out

    def run_engine(self, path, exts=("mp4", "pdf"), **kw):
        engine, items, modes, out = self.discover(path, **kw)
        chosen = [i for i in items if "*" in exts or i.ext in exts]
        stats = engine.download(chosen)
        files = sorted(os.path.relpath(os.path.join(d, f), out).replace(os.sep, "/")
                       for d, _, fs in os.walk(out) for f in fs)
        return stats, files, modes

    def test_apache(self):
        stats, files, modes = self.run_engine("/apache/")
        self.assertEqual(modes, ["Site type: listing"])
        self.assertEqual(files, ["sub/deep.pdf", "talk 1.mp4"])

    def test_apache_without_trailing_slash(self):
        _, files, _ = self.run_engine("/apache")
        self.assertEqual(files, ["sub/deep.pdf", "talk 1.mp4"])

    def test_iis_absolute_links(self):
        _, files, modes = self.run_engine("/iis/")
        self.assertEqual(modes, ["Site type: listing"])
        self.assertEqual(files, ["Docs/b.pdf", "a.pdf"])

    def test_python_http_server(self):
        _, files, _ = self.run_engine("/py/")
        self.assertEqual(files, ["c.mp4"])

    def test_nginx_json(self):
        _, files, modes = self.run_engine("/json/")
        self.assertEqual(modes, ["Site type: json"])
        self.assertEqual(files, ["inner/k.pdf", "j.mp4"])

    def test_generic_page(self):
        _, files, modes = self.run_engine("/page/talks.html", same_host_files=True)
        self.assertEqual(modes, ["Site type: page"])
        self.assertEqual(files, ["files/slides.pdf", "media/v1.mp4", "page/media/v2.mp4"])

    def test_page_depth_stays_under_start_folder(self):
        _, files, _ = self.run_engine("/page/talks.html", exts=("pdf",), depth=1, same_host_files=True)
        self.assertEqual(files, ["files/slides.pdf"])  # /talks/ is outside /page/, so not followed

    def test_any_extension(self):
        _, files, _ = self.run_engine("/apache/", exts=("*",))
        self.assertIn("notes.txt", files)

    def test_lazy_blurred_and_wrapped_images(self):
        engine, items, _, out = self.discover("/tricky/")
        paths = {extract.urllib.parse.urlparse(i.url).path for i in items}
        expected = {"/img/og.jpg", "/img/full1.jpg", "/img/next.png", "/wp-content/uploads/photo.jpg",
                    "/img/onlysmall.jpg", "/img/bg.webp", "/img/nos.jpg", "/img/state.avif",
                    "/img/s-1600.jpg", "/img/pin.jpg", "/img/custom.png"}
        self.assertEqual(paths, expected)
        self.assertTrue(all(i.kind == "image" for i in items))
        # The original of a resized copy is missing: the resized copy is used instead.
        stats = engine.download(items)
        self.assertEqual(stats["failed"], 0)
        self.assertTrue(os.path.exists(os.path.join(out, "img", "onlysmall.jpg")))

    def test_resume_partial(self):
        out = tempfile.mkdtemp()
        with open(os.path.join(out, "c.mp4.part"), "wb") as fh:
            fh.write(FILE_BODY[:1000])
        Engine(Options(url=self.base + "/py/", output_dir=out, delay=0), session=requests.Session()).run()
        with open(os.path.join(out, "c.mp4"), "rb") as fh:
            self.assertEqual(fh.read(), FILE_BODY)

    def test_save_pages_as_text(self):
        engine, items, modes, out = self.discover("/article/post.html", save_pages="text")
        pages = [i for i in items if i.kind == "page"]
        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0].name, "My Story.txt")
        engine.download(pages)
        text = open(os.path.join(out, pages[0].rel)).read()
        self.assertIn("first paragraph has real content", text)
        self.assertIn("second paragraph continues", text)
        self.assertNotIn("Site banner", text)   # header stripped
        self.assertNotIn("Copyright 2026", text)  # footer stripped

    def test_listing_heuristic_rejects_normal_page(self):
        self.assertFalse(looks_like_listing(PAGE, self.base + "/page/talks.html"))


class ParallelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        SERVER_LOG.update(ranges=[], active=0, max_active=0)

    def make(self, paths, log=None, stop=None, **kw):
        out = tempfile.mkdtemp()
        opts = Options(url=self.base + "/", output_dir=out, delay=0, segment_min=1024 * 1024, **kw)
        engine = Engine(opts, session=requests.Session(), log=log, stop_event=stop)
        engine.base_url = self.base + "/"
        items = [engine.add(self.base + p) for p in paths]
        return engine, items, out

    def read(self, out, rel):
        with open(os.path.join(out, *rel.split("/")), "rb") as fh:
            return fh.read()

    def test_large_file_uses_several_connections(self):
        engine, items, out = self.make(["/big/data.bin"], connections=6)
        stats = engine.download(items)
        self.assertEqual(stats["failed"], 0)
        self.assertEqual(self.read(out, "big/data.bin"), BIG_BODY)
        segment_requests = [r for r in SERVER_LOG["ranges"] if r != (0, 0)]
        self.assertGreaterEqual(len(segment_requests), 6)
        self.assertGreaterEqual(SERVER_LOG["max_active"], 3)
        self.assertFalse(os.path.exists(os.path.join(out, "big", "data.bin.part.json")))

    def test_segmented_download_resumes_after_stop(self):
        stop = threading.Event()

        def log(ev):
            if ev.get("status") == "dl_progress" and ev["done"] > len(BIG_BODY) * 0.3:
                stop.set()

        engine, items, out = self.make(["/big/throttled.bin"], log=log, stop=stop, connections=4)
        engine.download(items)
        self.assertTrue(os.path.exists(os.path.join(out, "big", "throttled.bin.part.json")))
        self.assertFalse(os.path.exists(os.path.join(out, "big", "throttled.bin")))

        SERVER_LOG["ranges"].clear()
        engine2 = Engine(Options(url=self.base + "/", output_dir=out, delay=0, segment_min=1024 * 1024,
                                 connections=4), session=requests.Session())
        engine2.base_url = self.base + "/"
        stats = engine2.download([engine2.add(self.base + "/big/throttled.bin")])
        self.assertEqual(stats["failed"], 0)
        self.assertEqual(self.read(out, "big/throttled.bin"), BIG_BODY)
        # Only the missing parts were fetched the second time.
        fetched = sum(e - s + 1 for s, e in SERVER_LOG["ranges"] if (s, e) != (0, 0))
        self.assertLess(fetched, len(BIG_BODY) * 0.85)

    def test_server_without_range_support(self):
        engine, items, out = self.make(["/norange/data.bin"], connections=4)
        stats = engine.download(items)
        self.assertEqual(stats["failed"], 0)
        self.assertEqual(self.read(out, "norange/data.bin"), BIG_BODY)

    def test_files_download_at_the_same_time(self):
        import time
        paths = [f"/slow/f{i}.bin" for i in range(8)]
        engine, items, out = self.make(paths, workers=4)
        start = time.monotonic()
        stats = engine.download(items)
        elapsed = time.monotonic() - start
        self.assertEqual(stats["downloaded"], 8)
        self.assertGreaterEqual(SERVER_LOG["max_active"], 3)
        self.assertLess(elapsed, 8 * 0.4 * 0.6)  # well under the sequential time


class SourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def discover(self, path, **kw):
        kw.setdefault("auto_render", False)
        out = tempfile.mkdtemp()
        events = []
        engine = Engine(Options(url=self.base + path, output_dir=out, delay=0, **kw),
                        session=requests.Session(), log=events.append)
        items = engine.discover()
        mode = [e["text"] for e in events if e.get("status") == "log" and e["text"].startswith("Site type:")]
        return engine, items, (mode[0] if mode else ""), out

    def rels(self, items):
        return sorted(i.rel for i in items)

    def test_s3_bucket(self):
        engine, items, mode, out = self.discover("/bucket/")
        self.assertEqual(mode, "Site type: s3")
        self.assertEqual(self.rels(items), ["mybucket/a.jpg", "mybucket/docs/b.pdf"])
        self.assertEqual(items[0].size, 5000)
        stats = engine.download(items)
        self.assertEqual(stats["failed"], 0)
        self.assertTrue(os.path.exists(os.path.join(out, "mybucket", "docs", "b.pdf")))

    def test_sitemap_files_only(self):
        _, items, mode, _ = self.discover("/sitemap.xml")
        self.assertEqual(mode, "Site type: sitemap")
        # page loc (talks.html) skipped when not saving pages; image + pdf kept
        self.assertEqual({i.url.rsplit("/", 1)[-1] for i in items}, {"photo.jpg", "doc.pdf"})

    def test_sitemap_with_pages(self):
        _, items, _, _ = self.discover("/sitemap.xml", save_pages="text")
        names = {i.url.rsplit("/", 1)[-1] for i in items}
        self.assertIn("talks.html", names)
        self.assertTrue(any(i.kind == "page" for i in items))

    def test_sitemap_index_recurses(self):
        _, items, _, _ = self.discover("/sitemap_index.xml")
        self.assertEqual({i.url.rsplit("/", 1)[-1] for i in items}, {"photo.jpg", "doc.pdf"})

    def test_rss_feed_enclosures(self):
        _, items, mode, _ = self.discover("/feed.xml")
        self.assertEqual(mode, "Site type: feed")
        kinds = {i.kind for i in items}
        self.assertEqual({i.url.rsplit("/", 1)[-1] for i in items}, {"ep1.mp3", "cover.jpg"})
        self.assertIn("audio", kinds)
        self.assertEqual(items[0].rel.split("/")[0], "My Podcast")


class UnwrapTests(unittest.TestCase):
    def test_unwrap(self):
        cases = {
            "https://a.com/_next/image?url=%2Fp%2Fx.jpg&w=640&q=75": "https://a.com/p/x.jpg",
            "https://a.com/cdn-cgi/image/width=300,quality=50/img/x.png": "https://a.com/img/x.png",
            "https://a.com/_ipx/w_200/img/x.webp": "https://a.com/img/x.webp",
            "https://a.com/u/2020/01/pic-1024x768.jpg": "https://a.com/u/2020/01/pic.jpg",
            "https://cdn.shop.com/files/shoe_300x300.jpg": "https://cdn.shop.com/files/shoe.jpg",
            "https://images.cms.io/x.jpg?w=200&h=100&fit=crop&id=7": "https://images.cms.io/x.jpg?id=7",
        }
        for wrapped, original in cases.items():
            self.assertEqual(extract.unwrap(wrapped), (original, wrapped))
        self.assertEqual(extract.unwrap("https://a.com/plain.jpg"), ("https://a.com/plain.jpg", None))

    def test_readable(self):
        html = ("<html><head><title>T</title></head><body><nav>menu</nav>"
                "<article><h1>Heading</h1><p>Body text here.</p></article>"
                "<footer>foot</footer></body></html>")
        title, body = extract.readable(html, "http://x/", "text")
        self.assertEqual(title, "Heading")
        self.assertIn("Body text here.", body)
        self.assertNotIn("menu", body)
        _, md = extract.readable(html, "http://x/", "md")
        self.assertIn("# ", md)


if __name__ == "__main__":
    unittest.main()
