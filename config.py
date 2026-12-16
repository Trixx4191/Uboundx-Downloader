# UnboundX Downloader Configuration

BASE_URL = "https://prozone.media/videos/browse"

OUTPUT_DIR = "./downloads"

EXTENSIONS = ["mp4", "mkv", "pdf", "pptx", "ppt", "zip"]

DELAY_SEC = 1.0

TIMEOUT_SEC = 120

# Site type: "auto" (detect), "listing", "json", "page", "media" or "peertube"
MODE = "auto"

# Page mode: how many levels of same-site links to follow (0 = start page only)
DEPTH = 0

# Load pages in a headless browser for JavaScript-heavy sites (needs Playwright)
RENDER = False

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "DNT": "1",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Cache-Control": "max-age=0",
}

