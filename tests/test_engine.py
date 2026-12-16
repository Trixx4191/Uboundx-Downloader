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

FILE_BODY = b"x" * 5000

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

ROUTES = {
    "/apache/": APACHE, "/apache/sub/": APACHE_SUB,
    "/iis/": IIS, "/iis/Docs/": IIS_DOCS,
    "/py/": PYSERVER,
    "/page/talks.html": PAGE, "/talks/more.html": MORE, "/page/more.html": MORE,
}
JSON_ROUTES = {"/json/": NGINX_JSON, "/json/inner/": NGINX_JSON_INNER}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path + "/" in ROUTES or path + "/" in JSON_ROUTES:
            self.send_response(301)
            self.send_header("Location", path + "/")
            self.end_headers()
            return
        if path in JSON_ROUTES:
            body, ctype = json.dumps(JSON_ROUTES[path]).encode(), "application/json"
        elif path in ROUTES:
            body, ctype = ROUTES[path].encode(), "text/html"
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


class EngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def run_engine(self, path, **kw):
        out = tempfile.mkdtemp()
        kw.setdefault("extensions", ["mp4", "pdf"])
        opts = Options(url=self.base + path, output_dir=out, delay=0, **kw)
        events = []
        engine = Engine(opts, session=requests.Session(), log=events.append)
        stats = engine.run()
        files = sorted(os.path.relpath(os.path.join(d, f), out)
                       for d, _, fs in os.walk(out) for f in fs)
        modes = [e["text"] for e in events if e.get("status") == "log" and e["text"].startswith("Mode:")]
        return stats, files, modes

    def test_apache(self):
        stats, files, modes = self.run_engine("/apache/")
        self.assertEqual(modes, ["Mode: listing"])
        self.assertEqual(files, ["sub/deep.pdf", "talk 1.mp4"])

    def test_apache_without_trailing_slash(self):
        _, files, _ = self.run_engine("/apache")
        self.assertEqual(files, ["sub/deep.pdf", "talk 1.mp4"])

    def test_iis_absolute_links(self):
        _, files, modes = self.run_engine("/iis/")
        self.assertEqual(modes, ["Mode: listing"])
        self.assertEqual(files, ["Docs/b.pdf", "a.pdf"])

    def test_python_http_server(self):
        _, files, _ = self.run_engine("/py/")
        self.assertEqual(files, ["c.mp4"])

    def test_nginx_json(self):
        _, files, modes = self.run_engine("/json/")
        self.assertEqual(modes, ["Mode: json"])
        self.assertEqual(files, ["inner/k.pdf", "j.mp4"])

    def test_generic_page(self):
        _, files, modes = self.run_engine("/page/talks.html", same_host_files=True)
        self.assertEqual(modes, ["Mode: page"])
        self.assertEqual(files, ["files/slides.pdf", "media/v1.mp4", "page/media/v2.mp4"])

    def test_page_depth_follows_links(self):
        _, files, _ = self.run_engine("/page/talks.html", depth=1, same_host_files=True, extensions=["pdf"])
        self.assertEqual(files, ["files/slides.pdf"])  # /talks/ is outside /page/, so not followed

    def test_any_extension(self):
        _, files, _ = self.run_engine("/apache/", extensions=["*"])
        self.assertIn("notes.txt", files)

    def test_resume_partial(self):
        out = tempfile.mkdtemp()
        with open(os.path.join(out, "c.mp4.part"), "wb") as fh:
            fh.write(FILE_BODY[:1000])
        opts = Options(url=self.base + "/py/", output_dir=out, delay=0, extensions=["mp4"])
        Engine(opts, session=requests.Session()).run()
        with open(os.path.join(out, "c.mp4"), "rb") as fh:
            self.assertEqual(fh.read(), FILE_BODY)

    def test_listing_heuristic_rejects_normal_page(self):
        self.assertFalse(looks_like_listing(PAGE, self.base + "/page/talks.html"))


if __name__ == "__main__":
    unittest.main()
