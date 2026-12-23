#!/usr/bin/env python3
"""YouTube to MP3 desktop downloader (tkinter + yt-dlp + ffmpeg)."""

import io
import json
import os
import queue
import re
import shutil
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import yt_dlp
from yt_dlp.utils import DownloadCancelled, sanitize_filename

try:
    from PIL import Image, ImageOps, ImageTk
except ImportError:
    Image = ImageOps = ImageTk = None

FROZEN = getattr(sys, "frozen", False)
if FROZEN:
    ROOT = Path(sys.executable).resolve().parent
    BUNDLE = Path(getattr(sys, "_MEIPASS", ROOT))
else:
    ROOT = Path(__file__).resolve().parent
    BUNDLE = ROOT
SETTINGS_FILE = ROOT / "settings.json"
APP_TITLE = "YouTube to MP3 Downloader by Mudae x Senryuu"
RETRY_LIMIT = 3
RETRY_DELAY_MS = 3000

QUALITY_CHOICES = [
    ("MP3 - Best quality (320 kbps)", "320"),
    ("MP3 - High quality (256 kbps)", "256"),
    ("MP3 - Standard quality (192 kbps)", "192"),
    ("MP3 - Small file (128 kbps)", "128"),
    ("MP3 - Audio book (64 kbps)", "64"),
]
SEPARATORS = ["_", " - ", " ", "."]
BROWSERS = ["None", "chrome", "edge", "firefox", "brave", "opera", "chromium"]

DEFAULT_SETTINGS = {
    "output_dir": str(ROOT / "downloads"),
    "quality": "192",
    "connections": 3,
    "auto_download": True,
    "skip_existing": True,
    "embed_cover": True,
    "max_playlist_items": 100,
    "prefix": "",
    "suffix": "",
    "numbering": False,
    "include_date": False,
    "separator": "_",
    "proxy": "",
    "cookies_browser": "None",
}

URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.I)
YT_HOST_RE = re.compile(r"^https?://([\w-]+\.)*(youtube\.com|youtu\.be|youtube-nocookie\.com)/", re.I)

BG = "#f1f3f5"
CARD = "#ffffff"
GREEN = "#16a34a"
GREEN_DARK = "#15803d"
BLUE = "#1e88e5"
BLUE_DARK = "#1769c2"
TEXT = "#111827"
MUTED = "#6b7280"
BORDER = "#e5e7eb"
ERROR = "#dc2626"
PLACEHOLDER = "#e5e7eb"

THUMB_W, THUMB_H = 140, 79


def find_ffmpeg():
    for base in (ROOT / "bin", BUNDLE / "bin"):
        for name in ("ffmpeg.exe", "ffmpeg"):
            if (base / name).is_file():
                return str(base)
    return shutil.which("ffmpeg")


def load_settings():
    s = dict(DEFAULT_SETTINGS)
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            s.update({k: v for k, v in data.items() if k in DEFAULT_SETTINGS})
    except Exception:
        pass
    if s["quality"] not in [v for _, v in QUALITY_CHOICES]:
        s["quality"] = "192"
    if s["separator"] not in SEPARATORS:
        s["separator"] = "_"
    if s["cookies_browser"] not in BROWSERS:
        s["cookies_browser"] = "None"
    return s


def save_settings(s):
    try:
        SETTINGS_FILE.write_text(json.dumps(s, indent=2), encoding="utf-8")
    except OSError:
        pass


def quality_label(q):
    for label, val in QUALITY_CHOICES:
        if val == q:
            return label
    return QUALITY_CHOICES[0][0]


def quality_from_label(label):
    for lab, val in QUALITY_CHOICES:
        if lab == label:
            return val
    return "192"


def truncate(s, n):
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def fmt_size(n):
    if not n:
        return ""
    if n >= 1e9:
        return f"{n / 1e9:.1f} GB"
    if n >= 1e6:
        return f"{n / 1e6:.1f} MB"
    return f"{max(n, 0) / 1000:.0f} kB"


def fmt_duration(sec):
    if not sec:
        return ""
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_speed(bps):
    if not bps:
        return ""
    return f"{bps / 1e6:.1f} MB/s" if bps >= 1e6 else f"{bps / 1e3:.0f} kB/s"


def fmt_eta(sec):
    if sec is None:
        return ""
    sec = int(sec)
    return f"{sec // 60}:{sec % 60:02d}" if sec >= 60 else f"{sec}s"


def short_error(exc):
    raw = str(exc).strip()
    msg = (raw.replace("ERROR:", "").strip().splitlines() or [exc.__class__.__name__])[0]
    low = msg.lower()
    if "sign in to confirm" in low or "private video" in low or ("age" in low and "restrict" in low):
        return "YouTube requires sign-in - pick a cookies browser in Options > Advanced"
    if "ffmpeg" in low:
        return "ffmpeg not found - check the bin folder"
    if "unsupported url" in low:
        return "Not a valid YouTube link"
    return msg[:150]


def extract_youtube_url(text):
    for m in URL_RE.finditer(text or ""):
        url = m.group(0).rstrip(").,;]}>\"'")
        if YT_HOST_RE.match(url):
            return url
    return None


def youtube_video_id(url):
    m = re.search(r"(?:youtu\.be/|/shorts/|/live/|/embed/|/v/)([A-Za-z0-9_-]{11})(?=[?&#/]|$)", url)
    if m:
        return m.group(1)
    m = re.search(r"[?&]v=([A-Za-z0-9_-]{11})(?=[&#]|$)", url)
    return m.group(1) if m else None


def url_has_playlist_param(url):
    if not re.search(r"[?&]list=", url):
        return False
    return not re.match(r"^https?://([\w-]+\.)*youtube\.com/playlist", url, re.I)


def thumbnail_candidates(info):
    cands = []

    def add(url):
        if url and url not in cands and "storyboard" not in url:
            cands.append(url)

    add(info.get("thumbnail"))
    for t in reversed(info.get("thumbnails") or []):
        add(t.get("url"))
    vid = info.get("id")
    if vid:
        add(f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg")
    return cands[:6]


def fetch_thumbnail_image(urls, proxy=None):
    if not Image or not urls:
        return None
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with opener.open(req, timeout=8) as resp:
                data = resp.read(3_000_000)
            img = Image.open(io.BytesIO(data)).convert("RGB")
            return ImageOps.fit(img, (THUMB_W, THUMB_H), Image.Resampling.LANCZOS)
        except Exception:
            continue
    return None


class DownloadItem:
    def __init__(self, uid, number, url):
        self.uid = uid
        self.number = number
        self.url = url
        self.title = url
        self.video_id = None
        self.duration = None
        self.upload_date = None
        self.size = None
        self.thumb_urls = []
        self.thumb_pil = None
        self.stage = "resolving"  # resolving|ready|queued|downloading|paused|processing|done|error|cancelled
        self.percent = 0.0
        self.speed = 0.0
        self.eta = None
        self.error = ""
        self.filepath = None
        self.skipped = False
        self.tempfile = None
        self.pause_event = threading.Event()
        self.cancel_requested = False
        self.in_flight = False
        self.whole_playlist = False
        self.restart_pending = False
        self.force_start = False
        self.retries = 0
        self.ui_sig = None


class OptionsDialog(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("Options")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.transient(app)

        s = app.settings
        self.conn_var = tk.StringVar(value=str(s["connections"]))
        self.maxpl_var = tk.StringVar(value=str(s["max_playlist_items"]))
        self.quality_var = tk.StringVar(value=quality_label(s["quality"]))
        self.auto_var = tk.BooleanVar(value=bool(s["auto_download"]))
        self.outdir_var = tk.StringVar(value=str(s["output_dir"]))
        self.skip_var = tk.BooleanVar(value=bool(s["skip_existing"]))
        self.cover_var = tk.BooleanVar(value=bool(s["embed_cover"]))
        self.prefix_var = tk.StringVar(value=s["prefix"])
        self.suffix_var = tk.StringVar(value=s["suffix"])
        self.sep_var = tk.StringVar(value=s["separator"])
        self.number_var = tk.BooleanVar(value=bool(s["numbering"]))
        self.date_var = tk.BooleanVar(value=bool(s["include_date"]))
        self.proxy_var = tk.StringVar(value=s["proxy"])
        self.cookies_var = tk.StringVar(value=s["cookies_browser"])
        self.preview_var = tk.StringVar()

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=14, pady=(14, 0))

        nb = ttk.Notebook(body)
        nb.pack(fill="both", expand=True)
        self.nb = nb

        self._build_general(nb)
        self._build_output(nb)
        self._build_filename(nb)
        self._build_network(nb)
        self._build_advanced(nb)

        for v in (self.prefix_var, self.suffix_var, self.sep_var, self.number_var, self.date_var):
            v.trace_add("write", self._update_preview)
        self._update_preview()

        btns = tk.Frame(self, bg=BG)
        btns.pack(fill="x", padx=14, pady=12)
        tk.Button(
            btns, text="Cancel", command=self.destroy, bg="#e5e7eb", fg=TEXT,
            activebackground="#d1d5db", relief="flat", bd=0, font=("Segoe UI", 10),
            padx=18, pady=6, cursor="hand2",
        ).pack(side="right")
        tk.Button(
            btns, text="OK", command=self._save, bg=BLUE, fg="white",
            activebackground=BLUE_DARK, activeforeground="white", relief="flat", bd=0,
            font=("Segoe UI", 10, "bold"), padx=24, pady=6, cursor="hand2",
        ).pack(side="right", padx=(0, 8))

        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Return>", lambda e: self._save())
        self.update_idletasks()
        x = app.winfo_rootx() + (app.winfo_width() - self.winfo_width()) // 2
        y = app.winfo_rooty() + (app.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        self.grab_set()
        self.focus_set()

    @staticmethod
    def _page(nb, title):
        f = tk.Frame(nb, bg=CARD, padx=18, pady=16)
        nb.add(f, text=title)
        f.grid_columnconfigure(0, weight=1)
        return f

    def _hint(self, parent, text, row):
        tk.Label(parent, text=text, bg=CARD, fg=MUTED, font=("Segoe UI", 9), justify="left",
                 wraplength=400).grid(row=row, column=0, columnspan=3, sticky="w", pady=(2, 0))

    def _build_general(self, nb):
        f = self._page(nb, "General")
        tk.Label(f, text="Number of simultaneous downloads:", bg=CARD, font=("Segoe UI", 10)).grid(row=0, column=0, sticky="w", pady=6)
        ttk.Spinbox(f, from_=1, to=10, textvariable=self.conn_var, width=6).grid(row=0, column=1, sticky="e", pady=6)
        tk.Label(f, text="Max items from a playlist or channel:", bg=CARD, font=("Segoe UI", 10)).grid(row=1, column=0, sticky="w", pady=6)
        ttk.Spinbox(f, from_=1, to=5000, textvariable=self.maxpl_var, width=6).grid(row=1, column=1, sticky="e", pady=6)
        tk.Label(f, text="Default format:", bg=CARD, font=("Segoe UI", 10)).grid(row=2, column=0, sticky="w", pady=6)
        ttk.Combobox(f, textvariable=self.quality_var, values=[l for l, _ in QUALITY_CHOICES],
                     state="readonly", width=30).grid(row=2, column=1, sticky="e", pady=6)
        tk.Checkbutton(f, text="Start downloading automatically after pasting", variable=self.auto_var,
                       bg=CARD, activebackground=CARD, font=("Segoe UI", 10), anchor="w").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(12, 2))

    def _build_output(self, nb):
        f = self._page(nb, "Output")
        f.grid_columnconfigure(0, weight=1)
        f.grid_columnconfigure(1, weight=3)
        tk.Label(f, text="Output folder:", bg=CARD, font=("Segoe UI", 10)).grid(row=0, column=0, sticky="w", pady=6)
        ttk.Entry(f, textvariable=self.outdir_var).grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        tk.Button(f, text="Browse...", command=self._browse, bg="#e5e7eb", fg=TEXT, activebackground="#d1d5db",
                  relief="flat", bd=0, font=("Segoe UI", 9), padx=12, pady=4, cursor="hand2").grid(
            row=2, column=0, sticky="w", pady=(0, 12))
        tk.Checkbutton(f, text="Skip downloading if the file already exists", variable=self.skip_var,
                       bg=CARD, activebackground=CARD, font=("Segoe UI", 10), anchor="w").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=3)
        tk.Checkbutton(f, text="Embed cover art (thumbnail) in the MP3", variable=self.cover_var,
                       bg=CARD, activebackground=CARD, font=("Segoe UI", 10), anchor="w").grid(
            row=4, column=0, columnspan=2, sticky="w", pady=3)
        self._hint(f, "MP3 files are always created at the quality selected on the main window.", 5)

    def _build_filename(self, nb):
        f = self._page(nb, "File name")
        rows = [("Name prefix:", self.prefix_var), ("Name suffix:", self.suffix_var)]
        for i, (label, var) in enumerate(rows):
            tk.Label(f, text=label, bg=CARD, font=("Segoe UI", 10)).grid(row=i, column=0, sticky="w", pady=6)
            ttk.Entry(f, textvariable=var, width=30).grid(row=i, column=1, sticky="e", pady=6)
        tk.Label(f, text="Separating character:", bg=CARD, font=("Segoe UI", 10)).grid(row=2, column=0, sticky="w", pady=6)
        box = ttk.Combobox(f, textvariable=self.sep_var, values=SEPARATORS, state="readonly", width=8)
        box.grid(row=2, column=1, sticky="e", pady=6)
        box.configure(values=["_", " - ", " ", "."])
        tk.Checkbutton(f, text="Numbering (01, 02, ...)", variable=self.number_var, bg=CARD,
                       activebackground=CARD, font=("Segoe UI", 10), anchor="w").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(10, 2))
        tk.Checkbutton(f, text="Include upload date in file name", variable=self.date_var, bg=CARD,
                       activebackground=CARD, font=("Segoe UI", 10), anchor="w").grid(
            row=4, column=0, columnspan=2, sticky="w", pady=2)
        tk.Label(f, text="Preview:", bg=CARD, font=("Segoe UI", 10, "bold")).grid(row=5, column=0, sticky="w", pady=(14, 2))
        tk.Label(f, textvariable=self.preview_var, bg=CARD, fg=BLUE, font=("Segoe UI", 9), anchor="w",
                 justify="left", wraplength=400).grid(row=6, column=0, columnspan=2, sticky="w")

    def _build_network(self, nb):
        f = self._page(nb, "Network")
        tk.Label(f, text="Proxy (leave empty to use the system settings):", bg=CARD, font=("Segoe UI", 10)).grid(
            row=0, column=0, sticky="w", pady=6)
        ttk.Entry(f, textvariable=self.proxy_var, width=44).grid(row=1, column=0, sticky="w", pady=(0, 6))
        self._hint(f, "Example: http://127.0.0.1:8080 or socks5://127.0.0.1:1080", 2)

    def _build_advanced(self, nb):
        f = self._page(nb, "Advanced")
        tk.Label(f, text="Use cookies from browser:", bg=CARD, font=("Segoe UI", 10)).grid(row=0, column=0, sticky="w", pady=6)
        ttk.Combobox(f, textvariable=self.cookies_var, values=BROWSERS, state="readonly", width=16).grid(
            row=0, column=1, sticky="e", pady=6)
        self._hint(f, "Lets the app use your browser's YouTube login for age-restricted or private videos. "
                      "Close that browser before downloading if reading its cookies fails.", 1)
        ff = self.app.ffmpeg or "not found"
        tk.Label(f, text=f"ffmpeg: {ff}", bg=CARD, fg=MUTED, font=("Segoe UI", 9)).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(14, 0))

    def _browse(self):
        d = filedialog.askdirectory(parent=self, title="Choose output folder",
                                    initialdir=self.outdir_var.get() or str(ROOT))
        if d:
            self.outdir_var.set(str(Path(d)))

    def _update_preview(self, *_):
        parts = []
        if self.prefix_var.get().strip():
            parts.append(self.prefix_var.get().strip())
        if self.number_var.get():
            parts.append("01")
        parts.append("My Video")
        if self.date_var.get():
            parts.append("2024-05-01")
        if self.suffix_var.get().strip():
            parts.append(self.suffix_var.get().strip())
        sep = self.sep_var.get() or "_"
        self.preview_var.set(sep.join(parts) + ".mp3")

    def _save(self):
        try:
            conn = int(self.conn_var.get())
            maxpl = int(self.maxpl_var.get())
            assert 1 <= conn <= 16 and 1 <= maxpl <= 10000
        except Exception:
            messagebox.showwarning("Options", "Please enter valid numbers.", parent=self)
            return
        outdir = Path(self.outdir_var.get().strip() or DEFAULT_SETTINGS["output_dir"]).expanduser()
        try:
            outdir.mkdir(parents=True, exist_ok=True)
        except OSError:
            messagebox.showwarning("Options", "Cannot create the output folder.", parent=self)
            return
        self.app.apply_settings({
            "output_dir": str(outdir),
            "quality": quality_from_label(self.quality_var.get()),
            "connections": conn,
            "max_playlist_items": maxpl,
            "auto_download": bool(self.auto_var.get()),
            "skip_existing": bool(self.skip_var.get()),
            "embed_cover": bool(self.cover_var.get()),
            "prefix": self.prefix_var.get().strip(),
            "suffix": self.suffix_var.get().strip(),
            "numbering": bool(self.number_var.get()),
            "include_date": bool(self.date_var.get()),
            "separator": self.sep_var.get() or "_",
            "proxy": self.proxy_var.get().strip(),
            "cookies_browser": self.cookies_var.get() or "None",
        })
        self.destroy()


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("920x640")
        self.minsize(820, 480)
        self.configure(bg=BG)
        self.settings = load_settings()
        self.ffmpeg = find_ffmpeg()
        self.items = []
        self.rows = {}
        self._uid = 0
        self._item_number = 0
        self._pool = ThreadPoolExecutor(max_workers=32, thread_name_prefix="ytmp3")
        self._sem = threading.Semaphore(max(1, int(self.settings["connections"])))
        self._ui_queue = queue.Queue()
        self._status_sig = None
        self._flash_text = ""
        self._flash_until = 0.0
        self._top_widget = None
        self._init_style()
        self._build_menu()
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Control-v>", lambda e: self.paste_from_clipboard())
        self.bind("<Control-V>", lambda e: self.paste_from_clipboard())
        self.bind("<Control-Shift-O>", lambda e: self.open_options())
        self.bind("<Control-Shift-o>", lambda e: self.open_options())
        self.after(120, self._tick)
        if not self.ffmpeg:
            self.after(300, lambda: messagebox.showwarning(
                APP_TITLE, "ffmpeg was not found.\n\nPut ffmpeg in the 'bin' folder next to this script "
                           "or install it on PATH, otherwise MP3 conversion will not work.", parent=self))

    # ---------- UI construction ----------

    def _init_style(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", padding=(14, 6), font=("Segoe UI", 10),
                        background="#e5e7eb", foreground="#374151")
        style.map("TNotebook.Tab", background=[("selected", CARD)], foreground=[("selected", TEXT)])
        style.configure("Item.Horizontal.TProgressbar", troughcolor="#e5e7eb", background=GREEN,
                        bordercolor="#e5e7eb", lightcolor=GREEN, darkcolor=GREEN, thickness=7)
        style.configure("Vertical.TScrollbar", background="#d1d5db", troughcolor=CARD,
                        bordercolor=CARD, arrowcolor=MUTED, relief="flat")
        style.configure("TCombobox", padding=4, fieldbackground=CARD, background=CARD,
                        foreground=TEXT, arrowcolor="#374151")
        style.map("TCombobox",
                  fieldbackground=[("readonly", CARD)],
                  foreground=[("readonly", TEXT)],
                  selectbackground=[("readonly", CARD)],
                  selectforeground=[("readonly", TEXT)])

    def _build_menu(self):
        menubar = tk.Menu(self)
        m_file = tk.Menu(menubar, tearoff=0)
        m_file.add_command(label="Paste URL", accelerator="Ctrl+V", command=self.paste_from_clipboard)
        m_file.add_command(label="Open list...", command=self.open_list)
        m_file.add_command(label="Save list...", command=self.save_list)
        m_file.add_separator()
        m_file.add_command(label="Exit", command=self._on_close)
        menubar.add_cascade(label="File", menu=m_file)

        m_dl = tk.Menu(menubar, tearoff=0)
        m_dl.add_command(label="Open Output folder", command=self.open_output_folder)
        m_dl.add_command(label="Remove All", command=self.remove_all)
        menubar.add_cascade(label="Downloads", menu=m_dl)

        m_tools = tk.Menu(menubar, tearoff=0)
        m_tools.add_command(label="Options", accelerator="Ctrl+Shift+O", command=self.open_options)
        menubar.add_cascade(label="Tools", menu=m_tools)

        m_help = tk.Menu(menubar, tearoff=0)
        m_help.add_command(label="About", command=self.show_about)
        menubar.add_cascade(label="Help", menu=m_help)
        self.config(menu=menubar)

    def _build_ui(self):
        outer = tk.Frame(self, bg=BG)
        outer.pack(fill="both", expand=True)

        toolbar = tk.Frame(outer, bg=BG)
        toolbar.pack(fill="x", padx=10, pady=(10, 8))

        self.paste_btn = tk.Button(
            toolbar, text="+  Paste", command=self.paste_from_clipboard, bg=GREEN, fg="white",
            activebackground=GREEN_DARK, activeforeground="white", relief="flat", bd=0,
            font=("Segoe UI", 11, "bold"), padx=18, pady=7, cursor="hand2")
        self.paste_btn.pack(side="left")

        self.quality_var = tk.StringVar(value=quality_label(self.settings["quality"]))
        self.quality_box = ttk.Combobox(toolbar, textvariable=self.quality_var,
                                        values=[l for l, _ in QUALITY_CHOICES], state="readonly",
                                        font=("Segoe UI", 10), width=32)
        self.quality_box.pack(side="left", padx=12)
        self.quality_box.bind("<<ComboboxSelected>>", self._on_quality_change)

        self.download_btn = tk.Button(
            toolbar, text="↓  Download", command=self.start_all_pending, bg=BLUE, fg="white",
            activebackground=BLUE_DARK, activeforeground="white", relief="flat", bd=0,
            font=("Segoe UI", 11, "bold"), padx=22, pady=7, cursor="hand2")
        self.download_btn.pack(side="right")

        card = tk.Frame(outer, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self.canvas = tk.Canvas(card, bg=CARD, highlightthickness=0)
        self.vsb = ttk.Scrollbar(card, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self._vsb_visible = False
        self.list_frame = tk.Frame(self.canvas, bg=CARD)
        self._list_win = self.canvas.create_window((0, 0), window=self.list_frame, anchor="nw")
        self.list_frame.bind("<Configure>", self._on_list_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.bind_all("<MouseWheel>", self._on_mousewheel)

        self.empty_label = tk.Label(
            self.list_frame, text="Paste a YouTube link to get started\n(Ctrl+V or the Paste button)",
            bg=CARD, fg=MUTED, font=("Segoe UI", 11), pady=70)
        self.empty_label.pack(fill="x")

        statusbar = tk.Frame(outer, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        statusbar.pack(fill="x", padx=10, pady=(0, 8))
        self.status_left = tk.Label(statusbar, text="No items", bg=CARD, fg=MUTED,
                                    font=("Segoe UI", 9), anchor="w", padx=8, pady=4)
        self.status_left.pack(side="left")
        self.status_right = tk.Label(statusbar, text="", bg=CARD, fg=MUTED,
                                     font=("Segoe UI", 9), anchor="e", padx=8, pady=4)
        self.status_right.pack(side="right")

    # ---------- helpers ----------

    def _flash(self, msg):
        self._flash_text = msg
        self._flash_until = time.time() + 3.0

    def _post(self, fn):
        self._ui_queue.put(fn)

    def _on_mousewheel(self, event):
        self.canvas.yview_scroll(int(-event.delta / 120), "units")

    def _on_list_configure(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self._update_scrollbar()

    def _on_canvas_configure(self, event):
        self.canvas.itemconfigure(self._list_win, width=event.width)
        self._update_scrollbar()

    def _update_scrollbar(self):
        need = self.list_frame.winfo_reqheight() > self.canvas.winfo_height() + 2
        if need and not self._vsb_visible:
            self.vsb.pack(side="right", fill="y")
            self._vsb_visible = True
        elif not need and self._vsb_visible:
            self.vsb.pack_forget()
            self._vsb_visible = False
            self.canvas.yview_moveto(0)

    def _update_empty_state(self):
        if self.items:
            self.empty_label.pack_forget()
        else:
            self.empty_label.pack(fill="x")

    def _refresh_top_widget(self):
        self._top_widget = None
        for w in self.list_frame.pack_slaves():
            if w is not self.empty_label:
                self._top_widget = w
                break

    # ---------- adding / resolving ----------

    def add_url(self, url, interactive=True):
        url = url.strip()
        dup = self._find_duplicate(url)
        if dup is not None:
            if not interactive:
                return dup
            if messagebox.askyesno("Paste URL", f"{url} is already in the list.\nDownload it again?",
                                   parent=self, default=messagebox.YES):
                self._restart_item(dup)
                return dup
            return None
        whole_playlist = False
        if interactive and url_has_playlist_param(url):
            whole_playlist = messagebox.askyesno(
                "Information",
                "This video may be part of a playlist. Would you like to try to download the whole playlist?",
                parent=self, default=messagebox.YES)
        item = self._add_item(url)
        item.whole_playlist = whole_playlist
        self._pool.submit(self._resolve, item)
        return item

    def _find_duplicate(self, url):
        vid = youtube_video_id(url)
        for it in self.items:
            if it.stage in ("error", "cancelled"):
                continue
            if it.url == url or (vid and it.video_id == vid):
                return it
        return None

    def _restart_item(self, item):
        item.percent = 0.0
        item.speed = 0.0
        item.eta = None
        item.error = ""
        item.skipped = False
        item.retries = 0
        item.tempfile = None
        item.filepath = None
        item.force_start = True
        item.pause_event.clear()
        if item.in_flight:
            item.cancel_requested = True
            item.restart_pending = True
        else:
            item.cancel_requested = False
            self._pool.submit(self._resolve, item)
        item.stage = "resolving"
        self._flash("Downloading again...")

    def _add_item(self, url, entry=None, after=None):
        self._uid += 1
        self._item_number += 1
        item = DownloadItem(self._uid, self._item_number, url)
        self.items.append(item)
        self._build_row(item, after=after)
        self._update_empty_state()
        if entry is not None:
            self._apply_entry(item, entry, flat=True)
            item.stage = "ready"
            self._after_resolved(item)
        return item

    def _apply_entry(self, item, info, flat=False):
        if info.get("title"):
            item.title = info["title"]
        if info.get("id"):
            item.video_id = info["id"]
        if info.get("duration"):
            item.duration = info.get("duration")
        if info.get("upload_date"):
            item.upload_date = info.get("upload_date")
        thumbs = thumbnail_candidates(info)
        if thumbs:
            item.thumb_urls = thumbs
        if flat and info.get("url"):
            item.url = info["url"]

    def _resolve(self, item):
        try:
            opts = {
                "quiet": True, "no_warnings": True, "skip_download": True,
                "extract_flat": "in_playlist", "noplaylist": not item.whole_playlist,
                "format": "bestaudio/best", "socket_timeout": 20,
            }
            proxy = self.settings["proxy"].strip()
            if proxy:
                opts["proxy"] = proxy
            cb = self.settings["cookies_browser"]
            if cb and cb != "None":
                opts["cookiesfrombrowser"] = (cb,)
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(item.url, download=False)
            if not info:
                raise RuntimeError("Could not fetch video info")

            if info.get("_type") == "playlist" or info.get("entries") is not None:
                entries = []
                for e in info.get("entries") or []:
                    if not e or not e.get("id"):
                        continue
                    if e.get("ie_key") not in (None, "Youtube"):
                        continue
                    if e.get("_type") == "playlist":
                        continue
                    entries.append(e)
                if not entries:
                    raise RuntimeError("Playlist is empty or unavailable")
                limit = max(1, int(self.settings["max_playlist_items"]))
                truncated = len(entries) > limit
                entries = entries[:limit]
                self._post(lambda: self._apply_playlist(item, entries, truncated))
            else:
                rd = (info.get("requested_downloads") or [{}])[0]
                size = (rd.get("filesize") or rd.get("filesize_approx")
                        or info.get("filesize_approx") or info.get("filesize"))
                self._post(lambda: self._finish_single(item, info, size))
        except Exception as e:
            msg = short_error(e)
            self._post(lambda: self._fail_resolve(item, msg))

    def _fail_resolve(self, item, msg):
        if item.uid not in self.rows:
            return
        self._handle_failure(item, msg, from_resolve=True)

    def _handle_failure(self, item, msg, from_resolve=False):
        if item.uid not in self.rows or item.cancel_requested:
            return
        if item.retries < RETRY_LIMIT:
            item.retries += 1
            item.error = msg
            item.stage = "retrying"
            self.after(RETRY_DELAY_MS, lambda: self._auto_retry(item, from_resolve))
        else:
            item.stage = "error"
            item.error = msg

    def _auto_retry(self, item, from_resolve):
        if item.uid not in self.rows or item.stage != "retrying" or item.cancel_requested:
            return
        item.error = ""
        if from_resolve:
            item.stage = "resolving"
            self._pool.submit(self._resolve, item)
        else:
            item.stage = "ready"
            self._start_item(item)

    def _is_duplicate(self, item):
        if not item.video_id:
            return False
        return any(other is not item and other.video_id == item.video_id
                   and other.stage not in ("error", "cancelled") for other in self.items)

    def _finish_single(self, item, info, size):
        if item.uid not in self.rows:
            return
        self._apply_entry(item, info)
        if self._is_duplicate(item):
            self.remove_item(item)
            self._flash("That video is already in the list")
            return
        if size:
            item.size = size
        item.retries = 0
        item.stage = "ready"
        self._after_resolved(item)

    def _apply_playlist(self, item, entries, truncated):
        if item.uid not in self.rows:
            return
        seen = {it.video_id for it in self.items
                if it is not item and it.video_id and it.stage not in ("error", "cancelled")}
        added = 0
        prev_sep = None
        for idx, e in enumerate(entries):
            vid = e.get("id")
            if idx == 0:
                if vid in seen:
                    self.remove_item(item)
                    self._flash("That video is already in the list")
                    continue
                self._apply_entry(item, e, flat=True)
                item.stage = "ready"
                self._after_resolved(item)
                seen.add(vid)
                added += 1
                prev_sep = self.rows[item.uid]["sep"]
            else:
                if vid in seen:
                    continue
                seen.add(vid)
                url = e.get("url") or f"https://www.youtube.com/watch?v={vid}"
                new_item = self._add_item(url, entry=e, after=prev_sep)
                prev_sep = self.rows[new_item.uid]["sep"]
                added += 1
        if added:
            self._flash(f"Added {added} item(s) from playlist" + (" (truncated)" if truncated else ""))

    def _after_resolved(self, item):
        if item.thumb_urls and Image and not item.thumb_pil:
            urls = list(item.thumb_urls)
            proxy = self.settings["proxy"].strip() or None

            def work():
                img = fetch_thumbnail_image(urls, proxy)
                if img is not None:
                    item.thumb_pil = img

            self._pool.submit(work)
        if self.settings["auto_download"] or item.force_start:
            self._start_item(item)

    # ---------- downloading ----------

    def _start_item(self, item):
        if item.stage not in ("ready", "cancelled", "error") or item.in_flight:
            return
        item.cancel_requested = False
        item.pause_event.clear()
        item.error = ""
        item.skipped = False
        item.stage = "queued"
        item.in_flight = True
        self._pool.submit(self._worker, item)

    def start_all_pending(self):
        pending = [it for it in self.items if it.stage == "ready" and not it.in_flight]
        for it in pending:
            self._start_item(it)
        if pending:
            self._flash(f"Downloading {len(pending)} item(s)...")
        elif self.items and all(it.stage == "done" for it in self.items):
            self._flash("Everything is already downloaded")

    def _worker(self, item):
        try:
            self._sem.acquire()
            try:
                self._do_download(item)
            finally:
                self._sem.release()
        finally:
            item.in_flight = False
            if item.restart_pending:
                item.restart_pending = False
                if item.uid in self.rows:
                    item.cancel_requested = False
                    item.percent = 0.0
                    item.speed = 0.0
                    item.eta = None
                    item.stage = "resolving"
                    self._pool.submit(self._resolve, item)
            else:
                item.force_start = False

    def _do_download(self, item):
        if item.cancel_requested:
            item.stage = "cancelled"
            return
        if not self.ffmpeg:
            item.stage = "error"
            item.error = "ffmpeg not found"
            return
        outdir = Path(self.settings["output_dir"]).expanduser()
        try:
            outdir.mkdir(parents=True, exist_ok=True)
        except OSError:
            item.stage = "error"
            item.error = "Cannot create output folder"
            return
        if self.settings["skip_existing"] and not item.force_start:
            existing = self._expected_path(item)
            if existing and existing.is_file():
                item.filepath = str(existing)
                item.percent = 100.0
                item.skipped = True
                item.retries = 0
                item.stage = "done"
                return
        try:
            with yt_dlp.YoutubeDL(self._ydl_opts(item)) as ydl:
                ydl.download([item.url])
            item.percent = 100.0
            item.retries = 0
            item.stage = "done"
            if item.tempfile:
                final = Path(item.tempfile).with_suffix(".mp3")
                if final.is_file():
                    item.filepath = str(final)
            if not item.filepath:
                ep = self._expected_path(item)
                if ep and ep.is_file():
                    item.filepath = str(ep)
        except DownloadCancelled:
            item.stage = "cancelled"
            self._cleanup_partial(item)
        except Exception as e:
            self._cleanup_partial(item)
            if item.cancel_requested:
                item.stage = "cancelled"
            else:
                msg = short_error(e)
                self._post(lambda: self._handle_failure(item, msg))

    def _cleanup_partial(self, item):
        if not item.tempfile:
            return
        for p in (Path(item.tempfile), Path(item.tempfile + ".part")):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass

    def _stem_template(self, item):
        s = self.settings
        sep = s["separator"] or "_"
        parts = []
        pre = s["prefix"].strip()
        if pre:
            parts.append(pre.replace("%", "%%"))
        if s["numbering"]:
            parts.append(f"{item.number:02d}")
        parts.append("%(title)s")
        if s["include_date"]:
            parts.append("%(upload_date>%Y-%m-%d)s")
        suf = s["suffix"].strip()
        if suf:
            parts.append(suf.replace("%", "%%"))
        return sep.join(parts)

    def _expected_path(self, item):
        if not item.video_id or not item.title:
            return None
        tpl = self._stem_template(item)
        if "%(upload_date" in tpl:
            if not item.upload_date or len(str(item.upload_date)) != 8:
                return None
            d = str(item.upload_date)
            tpl = tpl.replace("%(upload_date>%Y-%m-%d)s", f"{d[:4]}-{d[4:6]}-{d[6:8]}")
        stem = tpl.replace("%(title)s", item.title).replace("%(id)s", item.video_id).replace("%%", "%")
        stem = sanitize_filename(stem)
        return Path(self.settings["output_dir"]).expanduser() / f"{stem}.mp3"

    def _ydl_opts(self, item):
        s = self.settings
        outdir = Path(s["output_dir"]).expanduser()
        pps = [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": s["quality"]},
            {"key": "FFmpegMetadata", "add_metadata": True},
        ]
        if s["embed_cover"]:
            pps.append({"key": "EmbedThumbnail"})
        opts = {
            "format": "bestaudio/best",
            "outtmpl": {"default": str(outdir / (self._stem_template(item) + ".%(ext)s"))},
            "postprocessors": pps,
            "ffmpeg_location": self.ffmpeg,
            "noplaylist": True,
            "quiet": True, "no_warnings": True, "noprogress": True, "consoletitle": False,
            "progress_hooks": [lambda d: self._on_progress(item, d)],
            "postprocessor_hooks": [lambda d: self._on_pp(item, d)],
            "socket_timeout": 20,
            "retries": 3,
        }
        if s["embed_cover"]:
            opts["writethumbnail"] = True
        proxy = s["proxy"].strip()
        if proxy:
            opts["proxy"] = proxy
        cb = s["cookies_browser"]
        if cb and cb != "None":
            opts["cookiesfrombrowser"] = (cb,)
        return opts

    def _on_progress(self, item, d):
        if item.cancel_requested:
            raise DownloadCancelled("Cancelled by user")
        status = d.get("status")
        if status == "downloading":
            while item.pause_event.is_set():
                if item.cancel_requested:
                    raise DownloadCancelled("Cancelled by user")
                time.sleep(0.1)
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if total:
                item.size = total
            downloaded = d.get("downloaded_bytes") or 0
            if total:
                item.percent = downloaded / total * 100
            item.speed = d.get("speed") or 0
            item.eta = d.get("eta")
            if d.get("filename"):
                item.tempfile = d["filename"]
            item.stage = "downloading"
        elif status == "finished":
            if d.get("filename"):
                item.tempfile = d["filename"]
            item.percent = 100.0
            item.stage = "processing"

    def _on_pp(self, item, d):
        if item.cancel_requested:
            raise DownloadCancelled("Cancelled by user")
        if d.get("status") == "started":
            item.stage = "processing"

    # ---------- row widgets ----------

    def _build_row(self, item, after=None):
        parent = self.list_frame
        row = tk.Frame(parent, bg=CARD)
        row.grid_columnconfigure(1, weight=1)

        thumb_frame = tk.Frame(row, width=THUMB_W, height=THUMB_H, bg=PLACEHOLDER)
        thumb_frame.pack_propagate(False)
        thumb_label = tk.Label(thumb_frame, text="♪", bg=PLACEHOLDER, fg="#9ca3af", font=("Segoe UI", 22))
        thumb_label.pack(fill="both", expand=True)
        thumb_frame.grid(row=0, column=0, rowspan=2, padx=(6, 12), pady=8, sticky="nw")

        title_lbl = tk.Label(row, text=truncate(item.title, 56), bg=CARD, fg=TEXT,
                             font=("Segoe UI", 10), anchor="w", justify="left")
        title_lbl.grid(row=0, column=1, sticky="w", pady=(8, 0))
        sub_lbl = tk.Label(row, text="", bg=CARD, fg=MUTED, font=("Segoe UI", 9), anchor="w", justify="left")
        sub_lbl.grid(row=1, column=1, sticky="w", pady=(1, 8))

        pct_lbl = tk.Label(row, text="0.00%", bg=CARD, fg=MUTED, font=("Segoe UI", 9), anchor="e", width=7)
        pct_lbl.grid(row=0, column=2, sticky="e", padx=(8, 8), pady=(8, 0))
        pbar = ttk.Progressbar(row, style="Item.Horizontal.TProgressbar", length=190, maximum=100, value=0)
        pbar.grid(row=1, column=2, sticky="e", padx=(8, 8), pady=(1, 8))

        pause_btn = tk.Button(row, text="⏸", command=lambda: self._on_pause_click(item), bg=CARD,
                              fg="#374151", activebackground="#eef2f6", activeforeground=TEXT, relief="flat",
                              bd=0, font=("Segoe UI Symbol", 11), width=4, cursor="hand2", takefocus=0)
        pause_btn.grid(row=0, column=3, rowspan=2, padx=(2, 0))
        remove_btn = tk.Button(row, text="✕", command=lambda: self.remove_item(item), bg=CARD,
                               fg=MUTED, activebackground="#fee2e2", activeforeground=ERROR, relief="flat",
                               bd=0, font=("Segoe UI Symbol", 10), width=3, cursor="hand2", takefocus=0)
        remove_btn.grid(row=0, column=4, rowspan=2, padx=(0, 6))

        title_lbl.bind("<Double-Button-1>", lambda e: self._open_item(item))
        thumb_label.bind("<Double-Button-1>", lambda e: self._open_item(item))

        sep = tk.Frame(parent, bg=BORDER, height=1)

        anchor = None
        if after is not None:
            slaves = self.list_frame.pack_slaves()
            if after in slaves:
                idx = slaves.index(after)
                if idx + 1 < len(slaves):
                    anchor = slaves[idx + 1]
        elif self._top_widget is not None and self._top_widget.winfo_exists():
            anchor = self._top_widget
        if anchor is not None:
            row.pack(fill="x", padx=6, before=anchor)
            sep.pack(fill="x", padx=6, before=anchor)
        else:
            row.pack(fill="x", padx=6)
            sep.pack(fill="x", padx=6)
        if after is None:
            self._top_widget = row

        self.rows[item.uid] = {
            "row": row, "sep": sep, "thumb_frame": thumb_frame, "thumb_label": thumb_label,
            "thumb_photo": None, "title": title_lbl, "sub": sub_lbl, "pct": pct_lbl,
            "bar": pbar, "pause": pause_btn, "remove": remove_btn,
        }

    # ---------- item actions ----------

    def _on_pause_click(self, item):
        st = item.stage
        if st == "downloading":
            item.pause_event.set()
            item.stage = "paused"
        elif st == "paused":
            item.pause_event.clear()
            item.stage = "downloading"
        elif st in ("ready", "cancelled", "error"):
            item.retries = 0
            self._start_item(item)
        elif st == "done":
            self._open_item(item)

    def _open_item(self, item):
        if item.filepath and Path(item.filepath).is_file():
            try:
                os.startfile(item.filepath)
            except OSError:
                self._flash("Could not open the file")
        else:
            self._flash("File not found (moved or deleted?)")

    def remove_item(self, item):
        item.cancel_requested = True
        item.restart_pending = False
        item.pause_event.clear()
        w = self.rows.pop(item.uid, None)
        if w:
            w["row"].destroy()
            w["sep"].destroy()
        if item in self.items:
            self.items.remove(item)
        self._refresh_top_widget()
        self._update_empty_state()

    def remove_all(self):
        for it in list(self.items):
            it.cancel_requested = True
            it.restart_pending = False
            it.pause_event.clear()
            w = self.rows.pop(it.uid, None)
            if w:
                w["row"].destroy()
                w["sep"].destroy()
        self.items.clear()
        self._refresh_top_widget()
        self._update_empty_state()

    # ---------- menus / dialogs ----------

    def paste_from_clipboard(self):
        try:
            text = self.clipboard_get()
        except tk.TclError:
            text = ""
        url = extract_youtube_url(text)
        if not url:
            self._flash("No YouTube link found in clipboard")
            return
        self.add_url(url)

    def open_list(self):
        path = filedialog.askopenfilename(
            parent=self, title="Open list", filetypes=[("Text files", "*.txt"), ("All files", "*.*")])
        if not path:
            return
        try:
            lines = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            self._flash("Could not read the file")
            return
        count = 0
        for line in lines:
            url = extract_youtube_url(line)
            if url:
                self.add_url(url, interactive=False)
                count += 1
        self._flash(f"Added {count} link(s) from list" if count else "No YouTube links found in file")

    def save_list(self):
        if not self.items:
            self._flash("Nothing to save - the list is empty")
            return
        path = filedialog.asksaveasfilename(
            parent=self, title="Save list", defaultextension=".txt", initialfile="ytmp3-list.txt",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")])
        if not path:
            return
        try:
            Path(path).write_text("\n".join(it.url for it in self.items) + "\n", encoding="utf-8")
            self._flash(f"Saved {len(self.items)} link(s)")
        except OSError:
            self._flash("Could not save the file")

    def open_output_folder(self):
        d = Path(self.settings["output_dir"]).expanduser()
        try:
            d.mkdir(parents=True, exist_ok=True)
            os.startfile(str(d))
        except OSError:
            self._flash("Could not open the output folder")

    def open_options(self):
        return OptionsDialog(self)

    def show_about(self):
        messagebox.showinfo(
            APP_TITLE,
            "A local YouTube to MP3 downloader built with yt-dlp and ffmpeg.\n\n"
            "Paste a video, playlist or channel link, pick the MP3 quality, and the "
            "files are saved to the output folder.\n\n"
            "Only download content you have the right to save.",
            parent=self)

    def apply_settings(self, new):
        old_conn = int(self.settings["connections"])
        self.settings.update(new)
        save_settings(self.settings)
        self.quality_var.set(quality_label(self.settings["quality"]))
        if int(self.settings["connections"]) != old_conn:
            self._sem = threading.Semaphore(max(1, int(self.settings["connections"])))
        self._flash("Settings saved")

    def _on_quality_change(self, _event=None):
        self.settings["quality"] = quality_from_label(self.quality_var.get())
        save_settings(self.settings)

    def _on_close(self):
        for it in self.items:
            it.cancel_requested = True
            it.pause_event.clear()
        self._pool.shutdown(wait=False, cancel_futures=True)
        self.destroy()

    # ---------- periodic UI sync ----------

    def _sub_text(self, item):
        q = self.settings["quality"]
        stage = item.stage
        if stage == "resolving":
            return "Fetching video info…", MUTED
        if stage == "ready":
            dur = fmt_duration(item.duration)
            size = item.size
            if not size and item.duration:
                try:
                    size = int(item.duration * int(q) * 1000 / 8)
                except ValueError:
                    size = None
            parts = [p for p in (dur, f"{q} kbps", f"~{fmt_size(size)} audio" if size else "") if p]
            return "  ·  ".join(parts), MUTED
        if stage == "queued":
            return "Queued", MUTED
        if stage == "downloading":
            parts = [f"{q} kbps"]
            if item.speed:
                parts.append(fmt_speed(item.speed))
            if item.eta is not None:
                parts.append(f"ETA {fmt_eta(item.eta)}")
            return "  ·  ".join(parts), MUTED
        if stage == "paused":
            return f"Paused  ·  {q} kbps", "#b45309"
        if stage == "retrying":
            return truncate(f"Failed ({item.error}) - retrying {item.retries}/{RETRY_LIMIT}…", 56), "#b45309"
        if stage == "processing":
            return "Converting to MP3…", MUTED
        if stage == "done":
            if item.skipped:
                parts = ("Already downloaded (skipped)", fmt_duration(item.duration))
                return "  ·  ".join(p for p in parts if p), GREEN
            parts = ("Done", fmt_duration(item.duration), fmt_size(item.size))
            return "  ·  ".join(p for p in parts if p), GREEN
        if stage == "cancelled":
            return "Cancelled", MUTED
        if stage == "error":
            return truncate("Error: " + item.error, 56), ERROR
        return "", MUTED

    def _sync_item(self, item):
        w = self.rows.get(item.uid)
        if not w:
            return
        if item.thumb_pil is not None and w["thumb_photo"] is None and ImageTk:
            try:
                photo = ImageTk.PhotoImage(item.thumb_pil)
                w["thumb_photo"] = photo
                w["thumb_label"].configure(image=photo, text="")
            except Exception:
                pass
        sub, sub_color = self._sub_text(item)
        pct = max(0.0, min(100.0, item.percent or 0.0))
        sig = (item.title, item.stage, round(pct, 1), sub, sub_color)
        if sig == item.ui_sig:
            return
        item.ui_sig = sig
        w["title"].configure(text=truncate(item.title, 56))
        w["sub"].configure(text=sub, fg=sub_color)
        w["pct"].configure(text=f"{pct:.2f}%", fg=GREEN if item.stage == "done" else MUTED)
        w["bar"].configure(value=pct)
        pause = w["pause"]
        stage = item.stage
        if stage == "done":
            w["pct"].grid_remove()
            w["bar"].grid_remove()
        else:
            w["pct"].grid()
            w["bar"].grid()
        glyph_font = ("Segoe UI Symbol", 11)
        if stage == "downloading":
            pause.configure(text="⏸", state="normal", fg="#374151", font=glyph_font)
        elif stage in ("paused", "ready", "cancelled"):
            pause.configure(text="▶", state="normal", fg="#374151", font=glyph_font)
        elif stage == "error":
            pause.configure(text="↻", state="normal", fg="#374151", font=glyph_font)
        elif stage == "done":
            pause.configure(text="Open", state="normal", fg=BLUE, font=("Segoe UI", 9))
        else:
            pause.configure(text="⏸", state="disabled", fg="#9ca3af", disabledforeground="#9ca3af", font=glyph_font)

    def _sync_status(self):
        total = len(self.items)
        done = sum(1 for i in self.items if i.stage == "done")
        active = sum(1 for i in self.items
                     if i.stage in ("queued", "downloading", "processing", "resolving", "retrying"))
        errors = sum(1 for i in self.items if i.stage == "error")
        if time.time() < self._flash_until:
            left = self._flash_text
        elif total == 0:
            left = "No items"
        else:
            parts = [f"{total} item{'s' if total != 1 else ''}"]
            if done:
                parts.append(f"{done} done")
            if active:
                parts.append(f"{active} active")
            if errors:
                parts.append(f"{errors} failed")
            left = "  ·  ".join(parts)
        right = f"Output: {self.settings['output_dir']}"
        sig = (left, right)
        if sig != self._status_sig:
            self._status_sig = sig
            self.status_left.configure(text=left)
            self.status_right.configure(text=right)

    def _tick(self):
        try:
            while True:
                try:
                    fn = self._ui_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    fn()
                except Exception:
                    pass
            for item in list(self.items):
                self._sync_item(item)
            self._sync_status()
        finally:
            self.after(120, self._tick)


def main():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
