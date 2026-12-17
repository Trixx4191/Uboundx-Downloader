# UnboundX Downloader Configuration

BASE_URL = "https://prozone.media/videos/browse"

OUTPUT_DIR = "./downloads"

# CLI only: file extensions to download ("*" = everything found). The GUI lets you pick instead.
EXTENSIONS = ["*"]

DELAY_SEC = 0.5

TIMEOUT_SEC = 120

# Site type: "auto" (detect) or one of
# "page", "listing", "json", "sitemap", "feed", "s3", "github", "gitlab",
# "archive", "wayback", "gallery", "media", "peertube"
MODE = "auto"

# Page mode: how many levels of same-site links to follow (0 = start page only)
DEPTH = 0

# Load pages in a headless browser for JavaScript-heavy sites
# (uses Playwright, or a locally installed Chrome/Chromium as a fallback)
RENDER = False

# Parallel downloading: files at the same time, and connections per large file
# (large files on servers that allow it are split into pieces fetched simultaneously)
WORKERS = 4
CONNECTIONS = 4

# The most items one Load will list
MAX_ITEMS = 5000

# Page mode: save each page's readable text instead of only its files.
# "" (off), "text", "md" or "html".
SAVE_PAGES = ""

# Optional GitHub token: raises the API limit from 60 to 5000 requests/hour.
# Prefer the GITHUB_TOKEN environment variable so the token never ends up in git.
GITHUB_TOKEN = ""

# Optional GitLab token: needed for private or self-hosted GitLab projects.
# Prefer the GITLAB_TOKEN environment variable.
GITLAB_TOKEN = ""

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

