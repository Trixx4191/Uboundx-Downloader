#!/usr/bin/env python3
"""
One-step setup for UnboundX Downloader.

  python install.py               # everything
  python install.py --no-browser  # skip the ~170 MB Chromium download

Installs every Python dependency from requirements.txt into the Python you run
this with, then downloads the Chromium build Playwright uses for "Render
JavaScript". Safe to run again; it only fetches what is missing.
"""

import importlib.util
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHECKS = [
    ("requests", "requests"), ("bs4", "beautifulsoup4"), ("curl_cffi", "curl_cffi"),
    ("brotli", "brotli"), ("yt_dlp", "yt-dlp"), ("gallery_dl", "gallery-dl"),
    ("imageio_ffmpeg", "imageio-ffmpeg"), ("PIL", "pillow"), ("playwright", "playwright"),
]


def run(cmd):
    print("$", " ".join(cmd), flush=True)
    return subprocess.call(cmd)


def main():
    if sys.version_info < (3, 10):
        sys.exit("UnboundX needs Python 3.10 or newer.")
    pip = [sys.executable, "-m", "pip", "install", "--upgrade"]
    if sys.prefix == sys.base_prefix and not Path("/.dockerenv").exists():
        print("Tip: a virtual environment keeps these packages separate:  python -m venv .venv\n")
    code = run(pip + ["-r", str(HERE / "requirements.txt")])
    if code != 0:
        # Some systems block pip outside a virtual environment, or one package has no wheel yet.
        print("\nBulk install failed; installing packages one at a time...\n")
        for line in (HERE / "requirements.txt").read_text().splitlines():
            spec = line.split("#", 1)[0].strip()
            if spec:
                run(pip + [spec])

    if "--no-browser" not in sys.argv and importlib.util.find_spec("playwright"):
        print("\nDownloading the browser used by 'Render JavaScript'...")
        if run([sys.executable, "-m", "playwright", "install", "chromium"]) != 0:
            print("Could not install Playwright's Chromium. Rendering will use a locally installed "
                  "Chrome/Chromium instead, if there is one.")

    print("\nStatus:")
    missing = []
    for module, package in CHECKS:
        ok = importlib.util.find_spec(module) is not None
        print(f"  {'ok     ' if ok else 'MISSING'}  {package}")
        if not ok:
            missing.append(package)
    try:
        sys.path.insert(0, str(HERE))
        from engine import find_ffmpeg
        print(f"  {'ok     ' if find_ffmpeg() else 'MISSING'}  ffmpeg ({find_ffmpeg() or 'not found'})")
    except Exception:
        pass
    if missing:
        print("\nSome packages are missing; UnboundX still runs, with those features turned off.")
    else:
        print("\nAll set. Start the app with:  python gui.py")


if __name__ == "__main__":
    main()
