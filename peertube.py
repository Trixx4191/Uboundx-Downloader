import os
import time
import urllib.parse

from yt_dlp import YoutubeDL


def is_browse_url(url):
    parsed = urllib.parse.urlparse(url)
    return parsed.path.rstrip("/") == "/videos/browse"


def list_video_urls(browse_url, session, timeout):
    parsed = urllib.parse.urlparse(browse_url)
    api_url = urllib.parse.urlunparse((parsed.scheme, parsed.netloc, "/api/v1/videos", "", "", ""))
    start = 0
    page_size = 100

    while True:
        response = session.get(
            api_url,
            params={"start": start, "count": page_size, "sort": "-publishedAt"},
            timeout=timeout,
            headers={"Accept": "application/json"},
        )
        response.raise_for_status()
        payload = response.json()
        videos = payload.get("data", [])
        if not videos:
            return

        for video in videos:
            video_url = video.get("url")
            if video_url:
                yield video_url

        start += len(videos)
        if start >= payload.get("total", start):
            return


def download_videos(browse_url, output_dir, session, timeout, delay, log):
    os.makedirs(output_dir, exist_ok=True)
    options = {
        "outtmpl": os.path.join(output_dir, "%(uploader)s", "%(title)s [%(id)s].%(ext)s"),
        "format": "best[ext=mp4]/best",
        "continuedl": True,
        "noplaylist": True,
        "overwrites": False,
        "retries": 3,
        "socket_timeout": timeout,
        "quiet": True,
        "no_warnings": True,
        "progress_hooks": [lambda data: log(data)],
    }

    with YoutubeDL(options) as downloader:
        for video_url in list_video_urls(browse_url, session, timeout):
            log({"status": "video", "url": video_url})
            try:
                downloader.download([video_url])
            except Exception as exc:
                log({"status": "error", "url": video_url, "error": str(exc)})
            time.sleep(delay)