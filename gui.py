#!/usr/bin/env python3
"""
UnboundX Downloader - desktop app.

  1. Paste a URL and press Load: everything the site offers appears as thumbnails.
  2. Filter by type or name, pick what you want (or Select all).
  3. Press Download.

Run: python gui.py
"""

import io
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from tkinter import filedialog, ttk

from engine import MODES, Engine, Options, human_size, make_session, resolve_cfg

try:
    from PIL import Image, ImageOps, ImageTk
except ImportError:
    Image = None

# ---------------------------------------------------------------------------- theme

BG = "#0f1115"
PANEL = "#161a22"
CARD = "#1c212b"
CARD_HOVER = "#242a37"
BORDER = "#2a303d"
TEXT = "#e6e9ef"
MUTED = "#8a93a6"
ACCENT = "#4f8cff"
ACCENT_DARK = "#2f6be0"
SELECT_BG = "#1e2d4d"
GREEN = "#34c47c"
RED = "#ef5b5b"
AMBER = "#f0b340"

KIND_COLORS = {
    "image": "#7c5cff", "video": "#ff5c8a", "audio": "#20b2aa", "document": "#f08c3c",
    "archive": "#c9a227", "code": "#5aa9e6", "page": "#7f8ea3", "other": "#5f6b7d",
}
KIND_LABELS = [("all", "All"), ("image", "Images"), ("video", "Videos"), ("audio", "Audio"),
               ("document", "Documents"), ("archive", "Archives"), ("code", "Code"),
               ("page", "Pages"), ("other", "Other")]

CARD_W, THUMB_H, CARD_H, GAP = 184, 124, 196, 14


def pick_font(*families):
    available = set(tkfont.families())
    for family in families:
        if family in available:
            return family
    return "TkDefaultFont"


# ---------------------------------------------------------------------------- thumbnails

class ThumbLoader:
    """Fetches and shrinks thumbnails in background threads."""

    def __init__(self, on_ready):
        self.on_ready = on_ready
        self.pool = ThreadPoolExecutor(max_workers=6)
        self.local = threading.local()
        self.pending = set()
        self.generation = 0

    def session(self):
        if not hasattr(self.local, "s"):
            self.local.s, _ = make_session()
        return self.local.s

    def request(self, item):
        if Image is None or not item.thumb or item.id in self.pending:
            return
        self.pending.add(item.id)
        self.pool.submit(self._load, item, self.generation)

    def reset(self):
        self.generation += 1
        self.pending.clear()

    def _load(self, item, generation):
        image = None
        try:
            headers = {"Accept": "image/avif,image/webp,image/*,*/*;q=0.8"}
            if item.referer:
                headers["Referer"] = item.referer
            r = self.session().get(item.thumb, headers=headers, timeout=20, stream=True)
            r.raise_for_status()
            data = io.BytesIO()
            for chunk in r.iter_content(64 * 1024):
                data.write(chunk)
                if data.tell() > 12 * 1024 * 1024:
                    raise ValueError("thumbnail too large")
            data.seek(0)
            img = Image.open(data)
            img.draft("RGB", (CARD_W * 2, THUMB_H * 2))
            img = ImageOps.exif_transpose(img).convert("RGBA")
            img.thumbnail((CARD_W - 2, THUMB_H), Image.LANCZOS)
            canvas = Image.new("RGBA", (CARD_W - 2, THUMB_H), (0, 0, 0, 0))
            canvas.paste(img, ((CARD_W - 2 - img.width) // 2, (THUMB_H - img.height) // 2), img)
            image = canvas
        except Exception:
            image = None
        if generation == self.generation:
            self.on_ready(item.id, image)


# ---------------------------------------------------------------------------- app

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("UnboundX Downloader")
        self.configure(bg=BG)
        self.geometry("1280x820")
        self.minsize(980, 620)

        self.font = pick_font("Inter", "Segoe UI", "SF Pro Text", "Noto Sans", "Cantarell", "DejaVu Sans", "Helvetica")
        self.f_body = (self.font, 10)
        self.f_small = (self.font, 9)
        self.f_bold = (self.font, 10, "bold")
        self.f_title = (self.font, 15, "bold")
        self.f_badge = (self.font, 8, "bold")
        self.f_ext = (self.font, 18, "bold")
        self.fonts = {"small": tkfont.Font(family=self.font, size=9), "tiny": tkfont.Font(family=self.font, size=8)}
        self._fit_cache = {}

        self.session, self.backend = make_session()
        self.events = queue.Queue()
        self.stop_event = threading.Event()
        self.worker = None
        self.busy = None  # "discover" | "download" | None

        self.items = []           # every discovered Item
        self.by_id = {}
        self.shown = []           # items passing the filters, in order
        self.selected = set()
        self.state = {}           # id -> ("progress", frac) | ("done",) | ("fail", msg) | ("skip",)
        self.thumbs = {}          # id -> PhotoImage | None (failed)
        self.kind_filter = "all"
        self.hover = None
        self.last_clicked = None
        self.download_total = 0
        self.download_done = 0
        self._bytes_known = False

        self.thumb_loader = ThumbLoader(lambda i, img: self.events.put({"status": "_thumb", "id": i, "img": img}))

        self._style()
        self._build()
        self.after(40, self._poll)
        if Image is None:
            self._log("Pillow is not installed, so thumbnails are off: pip install pillow", "warn")

    # ------------------------------------------------------------------ styling
    def _style(self):
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure(".", background=BG, foreground=TEXT, fieldbackground=PANEL, bordercolor=BORDER,
                    lightcolor=BORDER, darkcolor=BORDER, troughcolor=PANEL, font=self.f_body,
                    focuscolor=ACCENT, selectbackground=ACCENT, selectforeground="white", insertcolor=TEXT)
        s.configure("TFrame", background=BG)
        s.configure("Panel.TFrame", background=PANEL)
        s.configure("TLabel", background=BG, foreground=TEXT)
        s.configure("Panel.TLabel", background=PANEL, foreground=TEXT)
        s.configure("Muted.TLabel", background=BG, foreground=MUTED, font=self.f_small)
        s.configure("PanelMuted.TLabel", background=PANEL, foreground=MUTED, font=self.f_small)
        s.configure("Title.TLabel", background=PANEL, foreground=TEXT, font=self.f_title)
        s.configure("TEntry", padding=(10, 7), fieldbackground=CARD, foreground=TEXT, bordercolor=BORDER)
        s.map("TEntry", bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)])
        s.configure("TButton", padding=(14, 7), background=CARD, foreground=TEXT, borderwidth=1, relief="flat")
        s.map("TButton", background=[("active", CARD_HOVER), ("disabled", PANEL)],
              foreground=[("disabled", MUTED)])
        s.configure("Small.TButton", padding=(10, 6))
        s.configure("Accent.TButton", background=ACCENT, foreground="white", bordercolor=ACCENT,
                    font=self.f_bold, padding=(18, 7))
        s.map("Accent.TButton", background=[("active", ACCENT_DARK), ("disabled", BORDER)],
              bordercolor=[("active", ACCENT_DARK)])
        s.configure("Danger.TButton", background=RED, foreground="white", bordercolor=RED,
                    font=self.f_bold, padding=(18, 7))
        s.map("Danger.TButton", background=[("active", "#c94646")])
        s.configure("Chip.TButton", padding=(9, 4), width=0, background=PANEL, foreground=MUTED, font=self.f_small,
                    bordercolor=BORDER)
        s.map("Chip.TButton", background=[("active", CARD_HOVER)])
        s.configure("ChipOn.TButton", padding=(9, 4), width=0, background=SELECT_BG, foreground=TEXT,
                    font=self.f_small, bordercolor=ACCENT)
        s.configure("TCheckbutton", background=PANEL, foreground=TEXT)
        s.map("TCheckbutton", background=[("active", PANEL)], indicatorcolor=[("selected", ACCENT)])
        s.configure("TCombobox", padding=(8, 6), fieldbackground=CARD, background=CARD, foreground=TEXT,
                    arrowcolor=TEXT)
        s.map("TCombobox", fieldbackground=[("readonly", CARD)], background=[("readonly", CARD), ("active", CARD_HOVER)], foreground=[("readonly", TEXT)],
              selectbackground=[("readonly", CARD)], selectforeground=[("readonly", TEXT)])
        s.configure("TSpinbox", padding=(8, 6), fieldbackground=CARD, foreground=TEXT, arrowcolor=TEXT,
                    background=CARD)
        s.map("TSpinbox", background=[("active", CARD_HOVER)])
        s.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor=CARD, bordercolor=PANEL,
                    lightcolor=ACCENT, darkcolor=ACCENT, thickness=6)
        s.configure("Vertical.TScrollbar", background=CARD, troughcolor=BG, bordercolor=BG, arrowcolor=MUTED,
                    gripcount=0)
        self.option_add("*TCombobox*Listbox.background", CARD)
        self.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.option_add("*TCombobox*Listbox.font", self.f_body)

    # ------------------------------------------------------------------ layout
    def _build(self):
        # ---- top panel: title + URL bar
        top = ttk.Frame(self, style="Panel.TFrame", padding=(18, 14, 18, 12))
        top.pack(side="top", fill="x")

        title_row = ttk.Frame(top, style="Panel.TFrame")
        title_row.pack(fill="x")
        ttk.Label(title_row, text="UnboundX", style="Title.TLabel").pack(side="left")
        ttk.Label(title_row, text="  paste a link, load it, pick what to download",
                  style="PanelMuted.TLabel").pack(side="left", pady=(4, 0))
        ttk.Label(title_row, text=f"engine: {self.backend}", style="PanelMuted.TLabel").pack(side="right")

        url_row = ttk.Frame(top, style="Panel.TFrame")
        url_row.pack(fill="x", pady=(10, 0))
        url_row.columnconfigure(0, weight=1)
        self.url_var = tk.StringVar(value=resolve_cfg("BASE_URL", ""))
        self.url_entry = ttk.Entry(url_row, textvariable=self.url_var, font=(self.font, 11))
        self.url_entry.grid(row=0, column=0, sticky="ew")
        self.url_entry.bind("<Return>", lambda e: self._toggle_load())
        self.load_btn = ttk.Button(url_row, text="Load", style="Accent.TButton", width=10, command=self._toggle_load)
        self.load_btn.grid(row=0, column=1, padx=(10, 0))

        opt_row = ttk.Frame(top, style="Panel.TFrame")
        opt_row.pack(fill="x", pady=(10, 0))
        ttk.Label(opt_row, text="Site type", style="PanelMuted.TLabel").pack(side="left", padx=(0, 6))
        self.mode_var = tk.StringVar(value=resolve_cfg("MODE", "auto"))
        ttk.Combobox(opt_row, textvariable=self.mode_var, values=MODES, state="readonly", width=9).pack(side="left")
        ttk.Label(opt_row, text="Follow links", style="PanelMuted.TLabel").pack(side="left", padx=(18, 6))
        self.depth_var = tk.IntVar(value=resolve_cfg("DEPTH", 0))
        depth_spin = ttk.Spinbox(opt_row, from_=0, to=5, textvariable=self.depth_var, width=3)
        depth_spin.pack(side="left")
        depth_spin.set(self.depth_var.get())
        ttk.Label(opt_row, text="levels deep", style="PanelMuted.TLabel").pack(side="left", padx=(6, 0))
        self.render_var = tk.BooleanVar(value=resolve_cfg("RENDER", False))
        ttk.Checkbutton(opt_row, text="Render JavaScript (slower, finds more)", variable=self.render_var) \
            .pack(side="left", padx=(18, 0))
        ttk.Button(opt_row, text="Settings", style="Chip.TButton", command=self._settings).pack(side="right")
        self.pages_var = tk.StringVar(value=resolve_cfg("SAVE_PAGES", "") or "no")
        ttk.Combobox(opt_row, textvariable=self.pages_var, values=["no", "text", "md", "html"],
                     state="readonly", width=5).pack(side="right", padx=(0, 6))
        ttk.Label(opt_row, text="Save page text", style="PanelMuted.TLabel").pack(side="right", padx=(0, 6))

        # ---- filter bar: type chips + search
        filt = ttk.Frame(self, padding=(18, 10, 18, 0))
        filt.pack(side="top", fill="x")
        self.chips = {}
        for key, label in KIND_LABELS:
            b = ttk.Button(filt, text=label, style="Chip.TButton", command=lambda k=key: self._set_kind(k))
            b.pack(side="left", padx=(0, 6))
            self.chips[key] = (b, label)
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *a: self._apply_filter())
        search = ttk.Entry(filt, textvariable=self.search_var, width=20)
        search.pack(side="right")
        ttk.Label(filt, text="Filter", style="Muted.TLabel").pack(side="right", padx=(0, 6))

        # ---- action bar: selection + output + download (always visible)
        act = ttk.Frame(self, padding=(18, 10, 18, 10))
        act.pack(side="top", fill="x")
        act.columnconfigure(4, weight=1)
        ttk.Button(act, text="Select all", style="Small.TButton", width=12, command=self._select_all).grid(row=0, column=0)
        ttk.Button(act, text="None", style="Small.TButton", width=6, command=self._select_none).grid(row=0, column=1, padx=6)
        ttk.Button(act, text="Invert", style="Small.TButton", width=8, command=self._invert).grid(row=0, column=2)
        self.sel_label = ttk.Label(act, text="Nothing loaded yet", style="Muted.TLabel")
        self.sel_label.grid(row=0, column=3, padx=14, sticky="w")

        out_frame = ttk.Frame(act)
        out_frame.grid(row=0, column=4, sticky="ew")
        out_frame.columnconfigure(1, weight=1)
        ttk.Label(out_frame, text="Save to", style="Muted.TLabel").grid(row=0, column=0, padx=(0, 6))
        self.out_var = tk.StringVar(value=resolve_cfg("OUTPUT_DIR", "./downloads"))
        ttk.Entry(out_frame, textvariable=self.out_var, width=16).grid(row=0, column=1, sticky="ew")
        ttk.Button(out_frame, text="Browse", style="Small.TButton", width=8, command=self._browse) \
            .grid(row=0, column=2, padx=(6, 0))
        ttk.Button(out_frame, text="Open", style="Small.TButton", width=6, command=self._open_folder) \
            .grid(row=0, column=3, padx=(6, 0))

        self.dl_btn = ttk.Button(act, text="Download", style="Accent.TButton", width=12,
                                 command=self._toggle_download)
        self.dl_btn.grid(row=0, column=5, padx=(12, 0))

        # ---- status bar + log (packed before the grid so they never get squeezed out)
        status = ttk.Frame(self, style="Panel.TFrame", padding=(18, 8))
        status.pack(side="bottom", fill="x")
        status.columnconfigure(0, weight=3, uniform="status")
        status.columnconfigure(1, weight=2, uniform="status")
        self.status_label = ttk.Label(status, text="Ready", style="Panel.TLabel", anchor="w")
        self.status_label.grid(row=0, column=0, sticky="ew")
        self.progress = ttk.Progressbar(status, mode="determinate", maximum=1.0)
        self.progress.grid(row=0, column=1, sticky="ew", padx=14)
        self.stats_label = ttk.Label(status, text="", style="PanelMuted.TLabel")
        self.stats_label.grid(row=0, column=2, padx=(0, 12))
        self.log_btn = ttk.Button(status, text="Show log", command=self._toggle_log)
        self.log_btn.grid(row=0, column=3)

        self.log_frame = ttk.Frame(self, style="Panel.TFrame")
        self.log_text = tk.Text(self.log_frame, height=9, bg=PANEL, fg=MUTED, insertbackground=TEXT,
                                relief="flat", font=("DejaVu Sans Mono", 9), wrap="word", padx=14, pady=8,
                                highlightthickness=0, borderwidth=0)
        log_scroll = ttk.Scrollbar(self.log_frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set, state="disabled")
        log_scroll.pack(side="right", fill="y")
        self.log_text.pack(fill="both", expand=True)
        for tag, color in (("info", MUTED), ("warn", AMBER), ("error", RED), ("ok", GREEN), ("dim", "#5b6375")):
            self.log_text.tag_configure(tag, foreground=color)
        self.log_visible = False

        # ---- thumbnail grid
        grid_frame = ttk.Frame(self)
        grid_frame.pack(side="top", fill="both", expand=True, padx=(18, 4), pady=(0, 8))
        self.canvas = tk.Canvas(grid_frame, bg=BG, highlightthickness=0, borderwidth=0)
        self.vbar = ttk.Scrollbar(grid_frame, orient="vertical", command=self._yview)
        self.canvas.configure(yscrollcommand=self.vbar.set)
        self.vbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda e: self._redraw())
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<Shift-Button-1>", lambda e: self._on_click(e, shift=True))
        self.canvas.bind("<Double-Button-1>", self._on_double)
        # Open the context menu on button RELEASE, not press: otherwise the release lands on the
        # menu's first entry and activates it, so right-click would instantly "Open in browser".
        self.canvas.bind("<ButtonRelease-3>", self._on_menu)
        self.canvas.bind("<ButtonRelease-2>", self._on_menu)       # some mice / trackpads
        self.canvas.bind("<Control-Button-1>", self._on_menu)      # macOS Control-click
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", lambda e: self._set_hover(None))
        for widget in (self.canvas,):
            widget.bind("<MouseWheel>", self._on_wheel)
            widget.bind("<Button-4>", lambda e: self._scroll(-3))
            widget.bind("<Button-5>", lambda e: self._scroll(3))
        self.bind("<Control-a>", lambda e: self._select_all() if self.focus_get() is not self.url_entry else None)

        self.menu = tk.Menu(self, tearoff=0, bg=CARD, fg=TEXT, activebackground=ACCENT, activeforeground="white",
                            relief="flat", borderwidth=0)
        # Dismiss the context menu when it loses focus or on Escape (some window managers
        # don't auto-close a popped-up menu on an outside click).
        self.menu.bind("<FocusOut>", lambda e: self.menu.unpost())
        self.menu.bind("<Escape>", lambda e: self.menu.unpost())
        self._update_chips()
        self._redraw()

    # ------------------------------------------------------------------ settings dialog
    def _settings(self):
        if not hasattr(self, "settings"):
            self.settings = {
                "workers": tk.IntVar(value=resolve_cfg("WORKERS", 4)),
                "connections": tk.IntVar(value=resolve_cfg("CONNECTIONS", 4)),
                "delay": tk.DoubleVar(value=resolve_cfg("DELAY_SEC", 0.5)),
                "timeout": tk.IntVar(value=resolve_cfg("TIMEOUT_SEC", 120)),
                "max_items": tk.IntVar(value=resolve_cfg("MAX_ITEMS", 5000)),
                "same_host": tk.BooleanVar(value=False),
                "assets": tk.BooleanVar(value=False),
            }
        win = tk.Toplevel(self, bg=PANEL)
        win.title("Settings")
        win.transient(self)
        win.resizable(False, False)
        frame = ttk.Frame(win, style="Panel.TFrame", padding=20)
        frame.pack(fill="both", expand=True)
        rows = [("Files at the same time", "workers", 1, 16), ("Connections per large file", "connections", 1, 16), ("Delay between requests (s)", "delay", 0, 30),
                ("Timeout (s)", "timeout", 10, 3600), ("Maximum items to list", "max_items", 50, 100000)]
        for r, (label, key, lo, hi) in enumerate(rows):
            ttk.Label(frame, text=label, style="Panel.TLabel").grid(row=r, column=0, sticky="w", pady=5)
            ttk.Spinbox(frame, from_=lo, to=hi, textvariable=self.settings[key], width=8,
                        increment=0.5 if key == "delay" else 1).grid(row=r, column=1, sticky="e", padx=(20, 0))
        ttk.Checkbutton(frame, text="Only files hosted on the same site", variable=self.settings["same_host"]) \
            .grid(row=len(rows), column=0, columnspan=2, sticky="w", pady=(10, 2))
        ttk.Checkbutton(frame, text="Also list scripts, stylesheets and fonts", variable=self.settings["assets"]) \
            .grid(row=len(rows) + 1, column=0, columnspan=2, sticky="w", pady=2)
        ttk.Button(frame, text="Done", style="Accent.TButton", command=win.destroy) \
            .grid(row=len(rows) + 2, column=0, columnspan=2, pady=(16, 0), sticky="e")
        win.grab_set()

    def _setting(self, key, default):
        if not hasattr(self, "settings"):
            return default
        try:
            return self.settings[key].get()
        except (tk.TclError, ValueError):
            return default

    def _engine_options(self):
        try:
            depth = max(0, int(self.depth_var.get()))
        except (tk.TclError, ValueError):
            depth = 0
        return Options(
            url=self.url_var.get().strip(), output_dir=self.out_var.get().strip() or "./downloads",
            mode=self.mode_var.get(), depth=depth, render=self.render_var.get(),
            delay=float(self._setting("delay", resolve_cfg("DELAY_SEC", 0.5))),
            timeout=int(self._setting("timeout", resolve_cfg("TIMEOUT_SEC", 120))),
            workers=max(1, int(self._setting("workers", resolve_cfg("WORKERS", 4)))),
            connections=max(1, int(self._setting("connections", resolve_cfg("CONNECTIONS", 4)))),
            max_items=int(self._setting("max_items", resolve_cfg("MAX_ITEMS", 5000))),
            same_host_files=bool(self._setting("same_host", False)),
            include_assets=bool(self._setting("assets", False)),
            save_pages=("" if self.pages_var.get() == "no" else self.pages_var.get()),
            follow_host=(self.pages_var.get() != "no" and depth > 0),
        )

    # ------------------------------------------------------------------ actions
    def _toggle_load(self):
        if self.busy:
            self._stop()
            return
        opts = self._engine_options()
        if not opts.url:
            self._set_status("Paste a link first.", RED)
            self.url_entry.focus_set()
            return
        self.items, self.by_id, self.shown = [], {}, []
        self.selected.clear()
        self.state.clear()
        self.thumbs.clear()
        self.thumb_loader.reset()
        self.canvas.yview_moveto(0)
        self._redraw()
        self._log(f"Loading {opts.url}", "info")
        self._start("discover", opts)

    def _toggle_download(self):
        if self.busy:
            self._stop()
            return
        chosen = [self.by_id[i] for i in self.selected if i in self.by_id]
        chosen.sort(key=lambda it: it.id)
        if not chosen:
            self._set_status("Select something to download first (or press Select all).", AMBER)
            return
        for it in chosen:
            self.state.pop(it.id, None)
        self.download_total, self.download_done = len(chosen), 0
        self._bytes_known = all(it.size for it in chosen)
        self.progress.configure(value=0)
        self._log(f"Downloading {len(chosen)} item(s) to {os.path.abspath(self.out_var.get())}", "info")
        self._start("download", self._engine_options(), chosen)

    def _start(self, kind, opts, items=None):
        self.stop_event = threading.Event()
        self.busy = kind
        self._update_buttons()
        engine = Engine(opts, session=self.session, log=self.events.put, stop_event=self.stop_event)

        def work():
            try:
                if kind == "discover":
                    engine.discover()
                else:
                    engine.download(items)
            except Exception as exc:
                self.events.put({"status": "log", "level": "error", "text": f"Error: {exc}"})
            self.events.put({"status": "_finished", "kind": kind})

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def _stop(self):
        self.stop_event.set()
        self._set_status("Stopping…", AMBER)

    def _update_buttons(self):
        if self.busy == "discover":
            self.load_btn.configure(text="Stop", style="Danger.TButton")
            self.dl_btn.state(["disabled"])
        elif self.busy == "download":
            self.dl_btn.configure(text="Stop", style="Danger.TButton")
            self.load_btn.state(["disabled"])
        else:
            self.load_btn.configure(text="Load", style="Accent.TButton")
            self.dl_btn.configure(text="Download", style="Accent.TButton")
            self.load_btn.state(["!disabled"])
            self.dl_btn.state(["!disabled"])

    def _browse(self):
        path = filedialog.askdirectory(initialdir=self.out_var.get() or ".")
        if path:
            self.out_var.set(path)

    def _open_folder(self):
        path = os.path.abspath(self.out_var.get() or "./downloads")
        os.makedirs(path, exist_ok=True)
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # noqa: S606
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as exc:
            self._log(f"Could not open folder: {exc}", "error")

    def _toggle_log(self):
        if self.log_visible:
            self.log_frame.pack_forget()
            self.log_btn.configure(text="Show log")
        else:
            self.log_frame.pack(side="bottom", fill="x", before=self.canvas.master)
            self.log_btn.configure(text="Hide log")
        self.log_visible = not self.log_visible

    # ------------------------------------------------------------------ selection & filters
    def _set_kind(self, kind):
        self.kind_filter = kind
        self._update_chips()
        self._apply_filter()

    def _update_chips(self):
        counts = {}
        for it in self.items:
            counts[it.kind] = counts.get(it.kind, 0) + 1
        for key, (button, label) in self.chips.items():
            n = len(self.items) if key == "all" else counts.get(key, 0)
            button.configure(text=f"{label}  {n}" if n else label,
                             style="ChipOn.TButton" if key == self.kind_filter else "Chip.TButton")
            if key != "all" and n == 0 and key != self.kind_filter:
                button.pack_forget()
            elif not button.winfo_manager():
                button.pack(side="left", padx=(0, 6))
        # keep chip order stable
        for key, (button, _) in self.chips.items():
            if button.winfo_manager():
                button.pack_forget()
                button.pack(side="left", padx=(0, 6))

    def _matches(self, it):
        if self.kind_filter != "all" and it.kind != self.kind_filter:
            return False
        q = self.search_var.get().strip().lower()
        return not q or q in it.rel.lower() or q in (it.title or "").lower() or q in it.url.lower()

    def _apply_filter(self):
        self.shown = [it for it in self.items if self._matches(it)]
        self._redraw()
        self._update_selection_label()

    def _select_all(self):
        self.selected.update(it.id for it in self.shown)
        self._after_select()

    def _select_none(self):
        self.selected.difference_update(it.id for it in self.shown)
        self._after_select()

    def _invert(self):
        for it in self.shown:
            self.selected.symmetric_difference_update({it.id})
        self._after_select()

    def _after_select(self):
        self._redraw()
        self._update_selection_label()

    def _update_selection_label(self):
        if not self.items:
            self.sel_label.configure(text="Nothing loaded yet")
            return
        size = sum(self.by_id[i].size for i in self.selected if i in self.by_id)
        hidden = len(self.shown) != len(self.items)
        text = f"{len(self.selected)} of {len(self.items)} selected"
        if size:
            text += f"  ·  {human_size(size)}"
        if hidden:
            text += f"  ·  showing {len(self.shown)}"
        self.sel_label.configure(text=text)

    # ------------------------------------------------------------------ grid geometry
    def _columns(self):
        width = max(self.canvas.winfo_width(), CARD_W + GAP)
        return max(1, (width + GAP) // (CARD_W + GAP))

    def _origin_x(self):
        cols = self._columns()
        used = cols * CARD_W + (cols - 1) * GAP
        return max(0, (self.canvas.winfo_width() - used) // 2)

    def _content_height(self):
        rows = (len(self.shown) + self._columns() - 1) // self._columns()
        return max(rows * (CARD_H + GAP) + GAP, self.canvas.winfo_height())

    def _yview(self, *args):
        self.canvas.yview(*args)
        self._redraw()

    def _scroll(self, units):
        self.canvas.yview_scroll(units, "units")
        self._redraw()

    def _on_wheel(self, event):
        delta = event.delta
        steps = -int(delta / 120) if abs(delta) >= 120 else (-1 if delta > 0 else 1)
        self._scroll(steps * 3)

    def _index_at(self, event):
        x = self.canvas.canvasx(event.x) - self._origin_x()
        y = self.canvas.canvasy(event.y) - GAP
        if x < 0 or y < 0:
            return None
        col, cx = divmod(int(x), CARD_W + GAP)
        row, cy = divmod(int(y), CARD_H + GAP)
        if col >= self._columns() or cx > CARD_W or cy > CARD_H:
            return None
        idx = row * self._columns() + col
        return idx if idx < len(self.shown) else None

    # ------------------------------------------------------------------ grid drawing
    def _redraw(self):
        c = self.canvas
        c.delete("all")
        height = self._content_height()
        c.configure(scrollregion=(0, 0, c.winfo_width(), height), yscrollincrement=20)
        if not self.shown:
            self._draw_empty()
            return
        cols = self._columns()
        top = c.canvasy(0)
        bottom = top + c.winfo_height()
        first_row = max(0, int((top - GAP) // (CARD_H + GAP)))
        last_row = int((bottom - GAP) // (CARD_H + GAP)) + 1
        ox = self._origin_x()
        for row in range(first_row, last_row + 1):
            for col in range(cols):
                idx = row * cols + col
                if idx >= len(self.shown):
                    return
                x = ox + col * (CARD_W + GAP)
                y = GAP + row * (CARD_H + GAP)
                self._draw_card(self.shown[idx], x, y)

    def _draw_empty(self):
        c = self.canvas
        w, h = c.winfo_width(), c.winfo_height()
        if self.busy == "discover":
            msg, sub = "Looking for files…", "Items appear here as they are found."
        elif self.items:
            msg, sub = "Nothing matches the filter", "Pick another type or clear the filter box."
        else:
            msg = "Paste a link above and press Load"
            sub = ("Directory listings, web pages, GitHub, archive.org, the Wayback Machine, PeerTube,\n"
                   "YouTube and 1000+ other video sites. Everything found shows up here to pick from.")
        c.create_text(w // 2, h // 2 - 16, text=msg, fill=TEXT, font=(self.font, 14, "bold"))
        c.create_text(w // 2, h // 2 + 22, text=sub, fill=MUTED, font=self.f_body, justify="center")

    def _draw_card(self, it, x, y):
        c = self.canvas
        selected = it.id in self.selected
        hover = it.id == self.hover
        fill = SELECT_BG if selected else (CARD_HOVER if hover else CARD)
        outline = ACCENT if selected else (BORDER if not hover else "#3a4254")
        _round_rect(c, x, y, x + CARD_W, y + CARD_H, 10, fill=fill, outline=outline, width=2 if selected else 1)

        # thumbnail or type tile
        tx, ty = x + 1, y + 1
        photo = self.thumbs.get(it.id)
        if photo:
            c.create_image(tx, ty, image=photo, anchor="nw")
        else:
            color = KIND_COLORS.get(it.kind, KIND_COLORS["other"])
            c.create_rectangle(tx + 8, ty + 8, tx + CARD_W - 10, ty + THUMB_H - 4, fill=_mix(color, fill, 0.18),
                               outline="")
            label = (it.ext or it.kind).upper()[:5] if it.method != "ytdlp" else ("VIDEO" if it.kind == "video" else "AUDIO")
            c.create_text(x + CARD_W // 2, ty + THUMB_H // 2, text=label, fill=color, font=self.f_ext)
            if it.thumb and Image is not None and it.id not in self.thumbs:
                self.thumb_loader.request(it)

        # kind badge
        color = KIND_COLORS.get(it.kind, KIND_COLORS["other"])
        badge = it.kind if it.kind != "document" else "doc"
        bw = 10 + len(badge) * 6
        _round_rect(c, x + 8, y + 8, x + 8 + bw, y + 24, 6, fill=color, outline="")
        c.create_text(x + 8 + bw / 2, y + 16, text=badge, fill="white", font=self.f_badge)

        # checkbox
        bx, by = x + CARD_W - 28, y + 8
        if selected:
            _round_rect(c, bx, by, bx + 20, by + 20, 5, fill=ACCENT, outline=ACCENT)
            c.create_text(bx + 10, by + 10, text="✓", fill="white", font=(self.font, 11, "bold"))
        else:
            _round_rect(c, bx, by, bx + 20, by + 20, 5, fill=_mix("#000000", fill, 0.35), outline="#9aa3b5")

        # name and details
        name = it.title if it.method == "ytdlp" and it.title else it.name
        c.create_text(x + 10, y + THUMB_H + 12, text=self._fit(name, CARD_W - 20, self.fonts["small"]),
                      anchor="nw", fill=TEXT, font=self.f_small)
        c.create_text(x + 10, y + THUMB_H + 32, text=self._fit(it.rel.rsplit("/", 1)[0] if "/" in it.rel else "",
                                                              CARD_W - 20, self.fonts["tiny"]),
                      anchor="nw", fill="#5b6375", font=(self.font, 8))
        detail = "  ·  ".join(p for p in (human_size(it.size), it.source) if p)
        c.create_text(x + 10, y + CARD_H - 10, text=self._fit(detail, CARD_W - 20, self.fonts["tiny"]),
                      anchor="sw", fill=MUTED, font=(self.font, 8))

        # download state
        st = self.state.get(it.id)
        if st:
            if st[0] == "progress":
                c.create_rectangle(x + 8, y + THUMB_H - 2, x + CARD_W - 8, y + THUMB_H + 2, fill=BORDER, outline="")
                c.create_rectangle(x + 8, y + THUMB_H - 2, x + 8 + (CARD_W - 16) * st[1], y + THUMB_H + 2,
                                   fill=ACCENT, outline="")
            else:
                color, text = {"done": (GREEN, "✓ saved"), "skip": (MUTED, "already saved"),
                               "fail": (RED, "failed")}[st[0]]
                _round_rect(c, x + 8, y + THUMB_H - 20, x + 8 + 12 + len(text) * 6, y + THUMB_H - 2, 6,
                            fill=color, outline="")
                c.create_text(x + 14, y + THUMB_H - 11, text=text, anchor="w", fill="white", font=self.f_badge)

    def _fit(self, text, width, font):
        """Trim text with an ellipsis so it fits in `width` pixels (cached)."""
        text = str(text or "")
        key = (text, width, str(font))
        hit = self._fit_cache.get(key)
        if hit is not None:
            return hit
        out = text
        if font.measure(text) > width:
            lo, hi = 0, len(text)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if font.measure(text[:mid] + "…") <= width:
                    lo = mid
                else:
                    hi = mid - 1
            out = text[:lo] + "…"
        if len(self._fit_cache) > 20000:
            self._fit_cache.clear()
        self._fit_cache[key] = out
        return out

    # ------------------------------------------------------------------ grid input
    def _on_click(self, event, shift=False):
        self.menu.unpost()
        self.canvas.focus_set()
        idx = self._index_at(event)
        if idx is None:
            return
        it = self.shown[idx]
        if shift and self.last_clicked is not None:
            ids = [s.id for s in self.shown]
            if self.last_clicked in ids:
                a, b = sorted((ids.index(self.last_clicked), idx))
                self.selected.update(ids[a:b + 1])
        elif it.id in self.selected:
            self.selected.discard(it.id)
        else:
            self.selected.add(it.id)
        self.last_clicked = it.id
        self._after_select()

    def _on_double(self, event):
        idx = self._index_at(event)
        if idx is not None:
            webbrowser.open(self.shown[idx].url)

    def _on_menu(self, event):
        idx = self._index_at(event)
        if idx is None:
            return
        it = self.shown[idx]
        m = self.menu
        m.delete(0, "end")
        m.add_command(label="Open in browser", command=lambda: webbrowser.open(it.url))
        m.add_command(label="Copy link", command=lambda: (self.clipboard_clear(), self.clipboard_append(it.url)))
        m.add_separator()
        m.add_command(label=f"Select all {it.kind} items",
                      command=lambda: (self.selected.update(s.id for s in self.items if s.kind == it.kind),
                                       self._after_select()))
        m.add_command(label=f"Select all .{it.ext} files" if it.ext else "Select same source",
                      command=lambda: (self.selected.update(
                          s.id for s in self.items if (s.ext == it.ext if it.ext else s.source == it.source)),
                          self._after_select()))
        st = self.state.get(it.id)
        if st and st[0] == "fail":
            m.add_separator()
            m.add_command(label=f"Error: {st[1][:60]}", state="disabled")
        m.tk_popup(event.x_root + 2, event.y_root + 2)
        return "break"

    def _on_motion(self, event):
        idx = self._index_at(event)
        self._set_hover(self.shown[idx].id if idx is not None else None)

    def _set_hover(self, item_id):
        if item_id != self.hover:
            self.hover = item_id
            self.canvas.configure(cursor="hand2" if item_id else "")
            if item_id and item_id in self.by_id and not self.busy:
                it = self.by_id[item_id]
                self.status_label.configure(text=self._fit(f"{it.title or it.name}   —   {it.url}",
                                                           max(200, self.status_label.winfo_width() - 10),
                                                           self.fonts["small"]), foreground=MUTED)
            elif not item_id and getattr(self, "_status", None):
                self._set_status(*self._status)
            self._redraw()

    # ------------------------------------------------------------------ events from workers
    def _poll(self):
        redraw = filter_dirty = False
        try:
            for _ in range(500):
                ev = self.events.get_nowait()
                status = ev.get("status")
                if status == "item":
                    it = ev["item"]
                    self.items.append(it)
                    self.by_id[it.id] = it
                    if self._matches(it):
                        self.shown.append(it)
                        redraw = True
                    filter_dirty = True
                elif status == "_thumb":
                    self.thumb_loader.pending.discard(ev["id"])
                    img = ev["img"]
                    self.thumbs[ev["id"]] = ImageTk.PhotoImage(img) if img is not None else None
                    redraw = True
                elif status == "log":
                    self._log(ev["text"], ev.get("level", "info"))
                    if ev.get("level") in ("warn", "error"):
                        self._set_status(ev["text"], AMBER if ev["level"] == "warn" else RED)
                elif status == "scan":
                    self._set_status(f"Scanning {ev['url']}")
                elif status == "phase":
                    self._on_phase(ev)
                elif status == "dl_start":
                    self.state[ev["id"]] = ("progress", 0.0)
                    redraw = True
                elif status == "dl_progress":
                    frac = ev["done"] / ev["total"] if ev.get("total") else 0.0
                    self.state[ev["id"]] = ("progress", min(frac, 1.0))
                    redraw = True
                elif status in ("dl_done", "dl_skip", "dl_fail"):
                    key = {"dl_done": "done", "dl_skip": "skip", "dl_fail": "fail"}[status]
                    self.state[ev["id"]] = (key, ev.get("error", ""))
                    self.download_done += 1
                    if not self._bytes_known:
                        self.progress.configure(value=self.download_done / max(1, self.download_total))
                    if status == "dl_fail":
                        self._log(f"Failed: {ev['name']}: {ev.get('error', '')}", "error")
                    elif status == "dl_done":
                        self._log(f"Saved {ev['name']} ({human_size(ev.get('bytes'))})", "ok")
                    redraw = True
                elif status == "speed":
                    eta = f" · {_fmt_eta(ev['eta'])} left" if ev.get("eta") else ""
                    total = f" of {human_size(ev['total'])}" if ev.get("total") else ""
                    active = sum(1 for v in self.state.values() if v[0] == "progress")
                    self._set_status(f"{human_size(ev['bps']) or '0 B'}/s · {human_size(ev['done']) or '0 B'}{total}"
                                     f"{eta} · {active} downloading")
                    if ev.get("total") and self._bytes_known:
                        self.progress.configure(value=min(1.0, ev["done"] / ev["total"]))
                elif status == "stats":
                    self.stats_label.configure(
                        text=f"{ev['downloaded']} saved · {ev['skipped']} skipped · {ev['failed']} failed"
                             f" · {human_size(ev['bytes']) or '0 B'}")
                elif status == "_finished":
                    self.busy = None
                    self._update_buttons()
                    if self.stop_event.is_set():
                        self._set_status("Stopped.", AMBER)
                    redraw = True
        except queue.Empty:
            pass
        if filter_dirty:
            self._update_chips()
            self._update_selection_label()
        if redraw:
            self._redraw()
        self.after(60, self._poll)

    def _on_phase(self, ev):
        phase = ev["phase"]
        if phase == "discover":
            self.progress.configure(mode="indeterminate")
            self.progress.start(12)
            self._set_status("Looking for files…")
        elif phase == "discovered":
            self.progress.stop()
            self.progress.configure(mode="determinate", value=0)
            n = ev.get("count", 0)
            self._set_status(f"Found {n} item(s). Pick what you want and press Download." if n else
                             "Nothing found. Try ticking Render JavaScript, raising Depth, or another site type.",
                             TEXT if n else AMBER)
        elif phase == "download":
            self.progress.configure(mode="determinate", value=0)
        elif phase == "done":
            msg = (f"Finished: {ev['downloaded']} saved, {ev['skipped']} already there, {ev['failed']} failed.")
            self._set_status(msg, GREEN if not ev["failed"] else AMBER)
            self._log(msg, "ok" if not ev["failed"] else "warn")

    def _set_status(self, text, color=TEXT):
        self._status = (text, color)
        width = max(200, self.status_label.winfo_width() - 10)
        self.status_label.configure(text=self._fit(text, width, self.fonts["small"]) if self.status_label.winfo_width() > 1
                                    else text, foreground=color)

    def _log(self, text, level="info"):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text + "\n", level)
        if int(self.log_text.index("end-1c").split(".")[0]) > 3000:
            self.log_text.delete("1.0", "500.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def destroy(self):
        self.stop_event.set()
        super().destroy()


# ---------------------------------------------------------------------------- drawing helpers

def _round_rect(c, x1, y1, x2, y2, r, **kw):
    points = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
              x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return c.create_polygon(points, smooth=True, **kw)


def _mix(c1, c2, t):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{int(b[i] + (a[i] - b[i]) * t):02x}" for i in range(3))


def _fmt_eta(seconds):
    seconds = int(seconds)
    if seconds >= 3600:
        return f"{seconds // 3600}h {seconds % 3600 // 60}m"
    return f"{seconds // 60}m {seconds % 60}s" if seconds >= 60 else f"{seconds}s"


def _ellipsize(text, n):
    text = str(text or "")
    return text if len(text) <= n else text[:n - 1] + "…"


if __name__ == "__main__":
    App().mainloop()
