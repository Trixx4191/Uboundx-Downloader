#!/usr/bin/env python3
"""
UnboundX Downloader - command line front end.

Works with directory indexes (Apache, nginx, lighttpd, Caddy, IIS, Python
http.server, h5ai, JSON listings), ordinary web pages, JavaScript-rendered
pages (with --render), PeerTube instances, and any site yt-dlp supports.
"""

import argparse
import sys

from engine import MODES, Engine, Options, make_session, resolve_cfg

DEFAULT_URL = resolve_cfg('BASE_URL', 'https://example.com/files/')
DEFAULT_OUTPUT_DIR = resolve_cfg('OUTPUT_DIR', './downloads')
DEFAULT_EXTENSIONS = resolve_cfg('EXTENSIONS', ['mp4', 'mkv', 'pdf', 'pptx', 'ppt'])
DEFAULT_DELAY = resolve_cfg('DELAY_SEC', 1.0)
DEFAULT_TIMEOUT = resolve_cfg('TIMEOUT_SEC', 120)
DEFAULT_CHUNK_SIZE = resolve_cfg('CHUNK_SIZE', 512 * 1024)
DEFAULT_MODE = resolve_cfg('MODE', 'auto')
DEFAULT_DEPTH = resolve_cfg('DEPTH', 0)
DEFAULT_RENDER = resolve_cfg('RENDER', False)


def build_parser():
    parser = argparse.ArgumentParser(
        description='Download files from directory listings, web pages, PeerTube and yt-dlp supported sites.')
    parser.add_argument('--url', '-u', dest='url', default=DEFAULT_URL, help='URL to download from')
    parser.add_argument('--out', '-o', dest='output_dir', default=DEFAULT_OUTPUT_DIR, help='Local output directory')
    parser.add_argument('--ext', nargs='+', dest='extensions', default=DEFAULT_EXTENSIONS,
                        help='File extensions to download ("*" for any file type)')
    parser.add_argument('--delay', type=float, default=DEFAULT_DELAY, help='Seconds between requests')
    parser.add_argument('--timeout', type=int, default=DEFAULT_TIMEOUT, help='Download timeout in seconds')
    parser.add_argument('--mode', choices=MODES, default=DEFAULT_MODE,
                        help='Site type. "auto" detects it (default)')
    parser.add_argument('--depth', type=int, default=DEFAULT_DEPTH,
                        help='Page mode: how many levels of same-site links to follow (default 0)')
    parser.add_argument('--render', action='store_true', default=DEFAULT_RENDER,
                        help='Render pages with Playwright for JavaScript-heavy sites')
    parser.add_argument('--same-host', action='store_true',
                        help='Page mode: only download files hosted on the same site')
    return parser


class ConsoleLog:
    ICONS = {"info": "[i]", "warn": "[!]", "error": "[X]", "dim": "[i]"}

    def __init__(self):
        self._progress = False

    def _end_progress(self):
        if self._progress:
            print()
            self._progress = False

    def __call__(self, ev):
        status = ev.get("status")
        if status == "progress":
            total, done = ev.get("total") or 0, ev.get("done") or 0
            pct = f"{done * 100 / total:5.1f}%" if total else f"{done / 1e6:8.1f} MB"
            print(f"\r  [D] {pct}  {ev.get('name', '')[:60]}", end="", flush=True)
            self._progress = True
            return
        self._end_progress()
        if status == "log":
            print(f"  {self.ICONS.get(ev['level'], '[i]')} {ev['text']}")
        elif status == "scan":
            print(f"\n  📂  {ev['url']}")
        elif status == "file_start":
            print(f"  [D] Downloading {ev['name']}")
        elif status == "file_done":
            print(f"  [✓] Saved {ev['name']}")
        elif status == "skip":
            print(f"  [S] Skipping existing file: {ev['name']}")
        elif status == "video":
            print(f"  [V] {ev['url']}")
        elif status == "fail":
            print(f"  [X] {ev['url']}: {ev['error']}")


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    url = (args.url or '').strip()
    if not url:
        parser.error('Missing URL. Provide --url or set BASE_URL in config.py')
    if not url.startswith(('http://', 'https://')):
        url = 'https://' + url

    opts = Options(
        url=url,
        output_dir=args.output_dir or DEFAULT_OUTPUT_DIR,
        extensions=[e.lower().lstrip('.') for e in args.extensions],
        delay=args.delay,
        timeout=args.timeout,
        mode=args.mode,
        depth=max(0, args.depth),
        render=args.render,
        chunk_size=DEFAULT_CHUNK_SIZE,
        same_host_files=args.same_host,
    )
    session, backend = make_session()

    print('=' * 60)
    print(f'URL        : {opts.url}')
    print(f'OUTPUT     : {opts.output_dir}')
    print(f'EXTENSIONS : {opts.extensions}')
    print(f'MODE       : {opts.mode}' + (f' (depth {opts.depth})' if opts.depth else ''))
    print(f'DELAY      : {opts.delay}s')
    print(f'TIMEOUT    : {opts.timeout}s')
    print(f'BACKEND    : {backend}' + (' + Playwright' if opts.render else ''))
    print('=' * 60)

    engine = Engine(opts, session=session, log=ConsoleLog())
    try:
        stats = engine.run()
    except KeyboardInterrupt:
        engine.stop.set()
        print('\n  [!] Stopped. Partial downloads are kept as .part files and resume next run.')
        return 130

    print('=' * 60)
    print(f"Done: {stats['downloaded']} downloaded, {stats['skipped']} skipped, "
          f"{stats['failed']} failed, {stats['bytes'] / 1e6:.1f} MB")
    return 1 if stats['failed'] and not stats['downloaded'] else 0


if __name__ == '__main__':
    sys.exit(main())
