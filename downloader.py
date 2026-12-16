#!/usr/bin/env python3
"""
UnboundX Downloader - command line front end.

Finds every file at a URL (directory indexes, web pages, JavaScript sites,
GitHub, archive.org, the Wayback Machine, PeerTube, gallery-dl and yt-dlp
sites) and downloads the ones matching --ext / --type.

  python downloader.py --url URL --list          # just show what is there
  python downloader.py --url URL --type image    # download every image
"""

import argparse
import sys

from engine import ALL_EXTENSIONS, MODES, Engine, Options, human_size, make_session, resolve_cfg
from extract import KINDS


def build_parser():
    parser = argparse.ArgumentParser(
        description="Download files from (almost) any site: directory listings, web pages, GitHub, "
                    "archive.org, the Wayback Machine, PeerTube and video sites.")
    parser.add_argument("--url", "-u", default=resolve_cfg("BASE_URL", ""), help="URL to download from")
    parser.add_argument("--out", "-o", dest="output_dir", default=resolve_cfg("OUTPUT_DIR", "./downloads"),
                        help="Output directory")
    parser.add_argument("--ext", nargs="+", dest="extensions", default=resolve_cfg("EXTENSIONS", ["*"]),
                        help='File extensions to download ("*" = any)')
    parser.add_argument("--type", nargs="+", dest="kinds", choices=KINDS, metavar="TYPE",
                        help=f"Only these kinds: {', '.join(KINDS)} (overrides --ext)")
    parser.add_argument("--mode", choices=MODES, default=resolve_cfg("MODE", "auto"),
                        help='Site type; "auto" detects it (default)')
    parser.add_argument("--depth", type=int, default=resolve_cfg("DEPTH", 0),
                        help="Page mode: levels of same-site links to follow (default 0)")
    parser.add_argument("--render", action="store_true", default=resolve_cfg("RENDER", False),
                        help="Load pages in headless Chromium (JavaScript sites, lazy-loaded media)")
    parser.add_argument("--no-auto-render", action="store_true",
                        help="Do not fall back to rendering when the raw HTML has nothing")
    parser.add_argument("--same-host", action="store_true", help="Page mode: skip files on other domains")
    parser.add_argument("--assets", action="store_true", help="Page mode: include scripts, stylesheets, fonts")
    parser.add_argument("--pages", nargs="?", const="text", choices=["text", "md", "html"], dest="save_pages",
                        help="Page mode: save each page's readable content as text (default), md or html")
    parser.add_argument("--follow-host", action="store_true",
                        help="Page mode: follow links anywhere on the same site, not just under the start URL")
    parser.add_argument("--link-contains", default="", metavar="TEXT",
                        help="Page mode: only follow links whose URL contains TEXT")
    parser.add_argument("--list", action="store_true", help="List what was found and exit without downloading")
    parser.add_argument("--max", type=int, dest="max_items", default=resolve_cfg("MAX_ITEMS", 5000),
                        help="Stop listing after this many items (default 5000)")
    parser.add_argument("--workers", "-j", type=int, default=resolve_cfg("WORKERS", 4),
                        help="Files downloaded at the same time (default 4)")
    parser.add_argument("--connections", "-c", type=int, default=resolve_cfg("CONNECTIONS", 4),
                        help="Parallel connections per large file (default 4, 1 = off)")
    parser.add_argument("--delay", type=float, default=resolve_cfg("DELAY_SEC", 0.5), help="Seconds between requests")
    parser.add_argument("--timeout", type=int, default=resolve_cfg("TIMEOUT_SEC", 120), help="Timeout in seconds")
    return parser


class ConsoleLog:
    ICONS = {"info": "[i]", "warn": "[!]", "error": "[X]", "dim": "   "}

    def __init__(self, quiet_items=True):
        self.quiet_items = quiet_items
        self._progress = False
        self._found = 0
        self._active = {}
        self._speed = ""

    def _end_progress(self):
        if self._progress:
            print()
            self._progress = False

    def __call__(self, ev):
        status = ev.get("status")
        if status in ("dl_progress", "speed"):
            # One status line for all parallel downloads: speed, ETA and the active files.
            if status == "speed":
                eta = f"  ETA {_fmt_eta(ev['eta'])}" if ev.get("eta") else ""
                total = f" / {human_size(ev['total'])}" if ev.get("total") else ""
                self._speed = f"{human_size(ev['bps']) or '0 B'}/s  {human_size(ev['done']) or '0 B'}{total}{eta}"
            else:
                total = ev.get("total") or 0
                self._active[ev["id"]] = (ev.get("name", ""), ev["done"] * 100 / total if total else None)
            files = "  ".join(f"{n[:18]} {p:3.0f}%" if p is not None else n[:18]
                              for n, p in list(self._active.values())[:3])
            print(f"\r  [D] {self._speed}  |  {files}"[:150].ljust(150), end="", flush=True)
            self._progress = True
            return
        if status == "item":
            self._found += 1
            if self._found % 25 == 0:
                print(f"\r  ... {self._found} items found", end="", flush=True)
                self._progress = True
            return
        self._end_progress()
        if status == "log":
            print(f"  {self.ICONS.get(ev['level'], '[i]')} {ev['text']}")
        elif status == "scan":
            print(f"  [>] {ev['url']}")
        elif status == "dl_start":
            print(f"  [D] {ev['name']}")
        elif status == "dl_done":
            self._active.pop(ev.get("id"), None)
            print(f"  [✓] {ev['name']}  {human_size(ev.get('bytes'))}")
        elif status == "dl_skip":
            print(f"  [S] already saved: {ev['name']}")
        elif status == "dl_fail":
            self._active.pop(ev.get("id"), None)
            print(f"  [X] {ev['name']}: {ev['error']}")
        elif status == "dl_skip":
            self._active.pop(ev.get("id"), None)


def _fmt_eta(seconds):
    seconds = int(seconds)
    if seconds >= 3600:
        return f"{seconds // 3600}h{seconds % 3600 // 60:02d}m"
    return f"{seconds // 60}m{seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


def make_filter(args):
    if args.kinds:
        kinds = set(args.kinds)
        return lambda it: it.kind in kinds
    exts = {e.lower().lstrip(".") for e in args.extensions}
    if exts & ALL_EXTENSIONS or args.kinds is None and args.save_pages:
        return None
    # yt-dlp items have no extension until downloaded: keep them when a video/audio type is asked for.
    media = exts & {"mp4", "mkv", "webm", "mp3", "m4a", "opus"}
    return lambda it: it.ext in exts or (it.method == "ytdlp" and bool(media))


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.url.strip():
        parser.error("Missing URL. Provide --url or set BASE_URL in config.py")

    opts = Options(
        url=args.url, output_dir=args.output_dir, mode=args.mode, depth=max(0, args.depth),
        render=args.render, auto_render=not args.no_auto_render, same_host_files=args.same_host,
        include_assets=args.assets, max_items=args.max_items, workers=max(1, args.workers),
        connections=max(1, args.connections), save_pages=args.save_pages or "",
        follow_host=args.follow_host, link_contains=args.link_contains,
        delay=args.delay, timeout=args.timeout, chunk_size=resolve_cfg("CHUNK_SIZE", 512 * 1024),
    )
    session, backend = make_session()
    print("=" * 64)
    print(f"URL      : {opts.url}")
    print(f"MODE     : {opts.mode}" + (f" (depth {opts.depth})" if opts.depth else "")
          + (" + render" if opts.render else ""))
    print(f"FILTER   : {' '.join(args.kinds) if args.kinds else ' '.join(args.extensions)}")
    print(f"OUTPUT   : {opts.output_dir}")
    print(f"PARALLEL : {opts.workers} files x {opts.connections} connections")
    print(f"BACKEND  : {backend}")
    print("=" * 64)

    engine = Engine(opts, session=session, log=ConsoleLog())
    try:
        items = engine.discover()
        keep = make_filter(args)
        chosen = [it for it in items if keep is None or keep(it)]
        if args.list:
            print()
            for it in items:
                mark = "*" if it in chosen else " "
                print(f" {mark} {it.kind:8} {human_size(it.size):>9}  {it.rel}")
                print(f"   {'':8} {'':>9}  {it.url}")
            print(f"\n{len(items)} found, {len(chosen)} match the filter (marked *).")
            return 0
        if not chosen:
            print(f"\nNothing matches the filter among {len(items)} item(s). Use --list to see them.")
            return 1
        print(f"\nDownloading {len(chosen)} of {len(items)} item(s)...")
        stats = engine.download(chosen)
    except KeyboardInterrupt:
        engine.stop.set()
        print("\n  [!] Stopped. Partial downloads are kept as .part files and resume next run.")
        return 130

    print("=" * 64)
    print(f"Done: {stats['downloaded']} downloaded, {stats['skipped']} skipped, "
          f"{stats['failed']} failed, {human_size(stats['bytes']) or '0 B'}")
    return 1 if stats["failed"] and not stats["downloaded"] else 0


if __name__ == "__main__":
    sys.exit(main())
