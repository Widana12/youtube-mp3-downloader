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
FORMAT_CHOICES = [
    ("MP4 - Video + audio (best quality)", "mp4"),
    ("MP3 - Best quality (320 kbps)", "320"),
    ("MP3 - High quality (256 kbps)", "256"),
    ("MP3 - Standard quality (192 kbps)", "192"),
    ("MP3 - Small file (128 kbps)", "128"),
    ("MP3 - Audio book (64 kbps)", "64"),
]
MP3_CHOICES = [(l, v) for l, v in FORMAT_CHOICES if v != "mp4"]
FORMAT_LABELS = dict(FORMAT_CHOICES)
FORMAT_KEY = {lab: val for lab, val in FORMAT_CHOICES}
for _k, _v in (("youtube", "mp3"), ("social", "mp4")):
    pass
SEPARATORS = ["_", " - ", " ", "."]
BROWSERS = ["None", "chrome", "edge", "firefox", "brave", "opera", "chromium"]

DEFAULT_SETTINGS = {
    "output_dir": str(ROOT / "downloads"),
    "quality": "192",
    "social_dir": str(ROOT / "downloads" / "Social"),
    "social_format": "mp4",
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
SOCIAL_HOST_RE = re.compile(
    r"^https?://([\w-]+\.)*(tiktok\.com|vm\.tiktok\.com|vt\.tiktok\.com|instagram\.com|"
    r"instagr\.am|facebook\.com|fb\.watch|fb\.com|m\.facebook\.com)/", re.I)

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
    if s["social_format"] not in FORMAT_KEY.values():
        s["social_format"] = "mp4"
    if not s.get("social_dir") or s["social_dir"] == DEFAULT_SETTINGS["social_dir"]:
        s["social_dir"] = str(Path(s["output_dir"]).expanduser() / "Social")
    return s


def save_settings(s):
    try:
        SETTINGS_FILE.write_text(json.dumps(s, indent=2), encoding="utf-8")
    except OSError:
        pass


def quality_label(q):
    return FORMAT_LABELS.get(q, FORMAT_CHOICES[0][0])


def quality_from_label(label):
    return FORMAT_KEY.get(label, "192")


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
        return "Not a valid link"
    if ("login required" in low or "cookies" in low) and ("facebook" in low or "instagram" in low
                                                        or "tiktok" in low or "rate-limit" in low
                                                        or "session" in low):
        return "This platform needs a cookies browser - pick one in Options > Advanced"
    if "video is private" in low or "this video is unavailable" in low:
        return "Video is private or unavailable"
    if "age-restricted" in low or "age restricted" in low:
        return "Age-restricted - pick a cookies browser in Options > Advanced"
    return msg[:150]


def extract_youtube_url(text):
    for m in URL_RE.finditer(text or ""):
        url = m.group(0).rstrip(").,;]}>\"'")
        if YT_HOST_RE.match(url):
            return url
    return None


def extract_social_url(text):
    for m in URL_RE.finditer(text or ""):
        url = m.group(0).rstrip(").,;]}>\"'")
        if SOCIAL_HOST_RE.match(url):
            return url
    return None


def social_platform(url):
    host = re.sub(r"^https?://", "", url or "", flags=re.I).split("/")[0].lower()
    if "tiktok" in host:
        return "tiktok"
    if "instagram" in host or "instagr.am" in host:
        return "instagram"
    if "facebook" in host or host.startswith("fb."):
        return "facebook"
    return None


def url_has_social_media(url):
    low = (url or "").lower()
    if "instagram.com" in low or "instagr.am" in low:
        return False
    return True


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
    url = str(info.get("webpage_url") or info.get("original_url") or "")
    if vid and YT_HOST_RE.match(url):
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
    def __init__(self, uid, number, url, fmt="mp3"):
        self.uid = uid
        self.number = number
        self.url = url
        self.fmt = fmt
        self.title = url
        self.video_id = None
        self.platform = None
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
        self.social_format_var = tk.StringVar(value=quality_label(s["social_format"]))
        self.auto_var = tk.BooleanVar(value=bool(s["auto_download"]))
        self.outdir_var = tk.StringVar(value=str(s["output_dir"]))
        self.social_dir_var = tk.StringVar(value=str(s["social_dir"]))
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
        tk.Label(f, text="Default format (Social tab):", bg=CARD, font=("Segoe UI", 10)).grid(row=3, column=0, sticky="w", pady=6)
        ttk.Combobox(f, textvariable=self.social_format_var, values=[l for l, _ in FORMAT_CHOICES],
                     state="readonly", width=30).grid(row=3, column=1, sticky="e", pady=6)
        tk.Checkbutton(f, text="Start downloading automatically after pasting", variable=self.auto_var,
                       bg=CARD, activebackground=CARD, font=("Segoe UI", 10), anchor="w").grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(12, 2))

    def _build_output(self, nb):
        f = self._page(nb, "Output")
        f.grid_columnconfigure(0, weight=1)
        f.grid_columnconfigure(1, weight=3)
        tk.Label(f, text="Output folder:", bg=CARD, font=("Segoe UI", 10)).grid(row=0, column=0, sticky="w", pady=6)
        ttk.Entry(f, textvariable=self.outdir_var).grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        tk.Button(f, text="Browse...", command=self._browse, bg="#e5e7eb", fg=TEXT, activebackground="#d1d5db",
                  relief="flat", bd=0, font=("Segoe UI", 9), padx=12, pady=4, cursor="hand2").grid(
            row=2, column=0, sticky="w", pady=(0, 12))
        tk.Label(f, text="Social tab output folder:", bg=CARD, font=("Segoe UI", 10)).grid(row=3, column=0, sticky="w", pady=6)
        ttk.Entry(f, textvariable=self.social_dir_var).grid(row=4, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        tk.Button(f, text="Browse...", command=self._browse_social, bg="#e5e7eb", fg=TEXT, activebackground="#d1d5db",
                  relief="flat", bd=0, font=("Segoe UI", 9), padx=12, pady=4, cursor="hand2").grid(
            row=5, column=0, sticky="w", pady=(0, 12))
        tk.Checkbutton(f, text="Skip downloading if the file already exists", variable=self.skip_var,
                       bg=CARD, activebackground=CARD, font=("Segoe UI", 10), anchor="w").grid(
            row=6, column=0, columnspan=2, sticky="w", pady=3)
        tk.Checkbutton(f, text="Embed cover art (thumbnail) in the MP3", variable=self.cover_var,
                       bg=CARD, activebackground=CARD, font=("Segoe UI", 10), anchor="w").grid(
            row=7, column=0, columnspan=2, sticky="w", pady=3)
        self._hint(f, "MP3 files are created at the quality selected on the main window; the Social tab saves "
                      "MP4 or MP3 depending on the format picked there.", 8)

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

    def _browse_social(self):
        d = filedialog.askdirectory(parent=self, title="Choose social output folder",
                                    initialdir=self.social_dir_var.get() or str(ROOT))
        if d:
            self.social_dir_var.set(str(Path(d)))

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
        social_dir = Path(self.social_dir_var.get().strip() or DEFAULT_SETTINGS["social_dir"]).expanduser()
        try:
            outdir.mkdir(parents=True, exist_ok=True)
            social_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            messagebox.showwarning("Options", "Cannot create the output folder.", parent=self)
            return
        self.app.apply_settings({
            "output_dir": str(outdir),
            "quality": quality_from_label(self.quality_var.get()),
            "social_dir": str(social_dir),
            "social_format": quality_from_label(self.social_format_var.get()),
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
        self.youtube_items = []
        self.social_items = []
        self.youtube_rows = {}
        self.social_rows = {}
        self._uid = 0
        self._item_number = 0
        self._pool = ThreadPoolExecutor(max_workers=32, thread_name_prefix="ytmp3")
        self._sem = threading.Semaphore(max(1, int(self.settings["connections"])))
        self._ui_queue = queue.Queue()
        self._status_sig = None
        self._flash_text = ""
        self._flash_until = 0.0
        self._top_widget = None
        self._top_widgets = {"youtube": None, "social": None}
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

        self.notebook = ttk.Notebook(outer)
        self.notebook.pack(fill="both", expand=True, padx=0, pady=(8, 0))

        self.youtube_tab = self._build_tab(self.notebook, "youtube", "YouTube MP3",
                                          "Paste a YouTube link to get started\n(Ctrl+V or the Paste button)")
        self.social_tab = self._build_tab(self.notebook, "social", "TikTok / Instagram / Facebook",
                                          "Paste a TikTok, Instagram or Facebook link to get started\n"
                                          "(Ctrl+V or the Paste button)")
        self.notebook.add(self.youtube_tab, text="  YouTube MP3  ")
        self.notebook.add(self.social_tab, text="  TikTok / Instagram / Facebook  ")

        self.paste_btn = self.youtube_paste_btn
        self.quality_var = self.youtube_quality_var
        self.quality_box = self.youtube_quality_box
        self.download_btn = self.youtube_download_btn
        self.canvas = self.youtube_canvas
        self.vsb = self.youtube_vsb
        self.list_frame = self.youtube_list_frame
        self._list_win = self.youtube_list_win
        self.empty_label = self.youtube_empty_label
        self.status_left = self.youtube_status_left
        self.status_right = self.youtube_status_right

    def _build_tab(self, notebook, key, format_label, empty_text):
        tab = tk.Frame(notebook, bg=BG)

        toolbar = tk.Frame(tab, bg=BG)
        toolbar.pack(fill="x", padx=10, pady=(10, 8))

        paste_btn = tk.Button(
            toolbar, text="+  Paste", command=self.paste_from_clipboard, bg=GREEN, fg="white",
            activebackground=GREEN_DARK, activeforeground="white", relief="flat", bd=0,
            font=("Segoe UI", 11, "bold"), padx=18, pady=7, cursor="hand2")
        paste_btn.pack(side="left")

        choices = QUALITY_CHOICES if key == "youtube" else FORMAT_CHOICES
        if key == "youtube":
            fmt_var = tk.StringVar(value=quality_label(self.settings["quality"]))
            fmt_box = ttk.Combobox(toolbar, textvariable=fmt_var, values=[l for l, _ in MP3_CHOICES],
                                   state="readonly", font=("Segoe UI", 10), width=32)
        else:
            fmt_var = tk.StringVar(value=quality_label(self.settings["social_format"]))
            fmt_box = ttk.Combobox(toolbar, textvariable=fmt_var, values=[l for l, _ in FORMAT_CHOICES],
                                   state="readonly", font=("Segoe UI", 10), width=36)
        fmt_box.pack(side="left", padx=12, expand=False)
        fmt_box.bind("<<ComboboxSelected>>", lambda e, k=key: self._on_format_change(k))
        tk.Label(toolbar, text=format_label, bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(side="left", padx=(0, 12))

        download_btn = tk.Button(
            toolbar, text="↓  Download", command=self.start_all_pending, bg=BLUE, fg="white",
            activebackground=BLUE_DARK, activeforeground="white", relief="flat", bd=0,
            font=("Segoe UI", 11, "bold"), padx=22, pady=7, cursor="hand2")
        download_btn.pack(side="right")

        card = tk.Frame(tab, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        canvas = tk.Canvas(card, bg=CARD, highlightthickness=0)
        vsb = ttk.Scrollbar(card, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        canvas.pack(side="left", fill="both", expand=True)
        list_frame = tk.Frame(canvas, bg=CARD)
        list_win = canvas.create_window((0, 0), window=list_frame, anchor="nw")
        list_frame.bind("<Configure>", lambda e, k=key: self._on_list_configure(k, e))
        canvas.bind("<Configure>", lambda e, k=key: self._on_canvas_configure(k, e))

        empty_label = tk.Label(list_frame, text=empty_text, bg=CARD, fg=MUTED,
                               font=("Segoe UI", 11), pady=70)
        empty_label.pack(fill="x")

        statusbar = tk.Frame(tab, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        statusbar.pack(fill="x", padx=10, pady=(0, 8))
        status_left = tk.Label(statusbar, text="No items", bg=CARD, fg=MUTED,
                               font=("Segoe UI", 9), anchor="w", padx=8, pady=4)
        status_left.pack(side="left")
        status_right = tk.Label(statusbar, text="", bg=CARD, fg=MUTED,
                                font=("Segoe UI", 9), anchor="e", padx=8, pady=4)
        status_right.pack(side="right")

        setattr(self, f"{key}_tab", tab)
        setattr(self, f"{key}_paste_btn", paste_btn)
        setattr(self, f"{key}_quality_var", fmt_var)
        setattr(self, f"{key}_quality_box", fmt_box)
        setattr(self, f"{key}_download_btn", download_btn)
        setattr(self, f"{key}_canvas", canvas)
        setattr(self, f"{key}_vsb", vsb)
        setattr(self, f"{key}_list_frame", list_frame)
        setattr(self, f"{key}_list_win", list_win)
        setattr(self, f"{key}_empty_label", empty_label)
        setattr(self, f"{key}_status_left", status_left)
        setattr(self, f"{key}_status_right", status_right)
        self._vsb_visible = getattr(self, "_vsb_visible", {"youtube": False, "social": False})
        self._vsb_visible[key] = False
        self.fmt_vars = getattr(self, "fmt_vars", {})
        self.fmt_vars[key] = fmt_var
        return tab

    def current_tab(self):
        try:
            return "social" if self.notebook.index(self.notebook.select()) == 1 else "youtube"
        except Exception:
            return "youtube"

    def _tab_widgets(self, key):
        return {
            "canvas": getattr(self, f"{key}_canvas"),
            "vsb": getattr(self, f"{key}_vsb"),
            "list_frame": getattr(self, f"{key}_list_frame"),
        }

    # ---------- helpers ----------

    def _flash(self, msg):
        self._flash_text = msg
        self._flash_until = time.time() + 3.0

    def _post(self, fn):
        self._ui_queue.put(fn)

    def _on_mousewheel(self, event):
        key = self.current_tab()
        canvas = self._tab_widgets(key)["canvas"]
        canvas.yview_scroll(int(-event.delta / 120), "units")

    def _on_list_configure(self, key, _event=None):
        w = self._tab_widgets(key)
        w["canvas"].configure(scrollregion=w["canvas"].bbox("all"))
        self._update_scrollbar(key)

    def _on_canvas_configure(self, key, event):
        w = self._tab_widgets(key)
        w["canvas"].itemconfigure(getattr(self, f"{key}_list_win"), width=event.width)
        self._update_scrollbar(key)

    def _update_scrollbar(self, key="youtube"):
        w = self._tab_widgets(key)
        need = w["list_frame"].winfo_reqheight() > w["canvas"].winfo_height() + 2
        if need and not self._vsb_visible[key]:
            w["vsb"].pack(side="right", fill="y")
            self._vsb_visible[key] = True
        elif not need and self._vsb_visible[key]:
            w["vsb"].pack_forget()
            self._vsb_visible[key] = False
            w["canvas"].yview_moveto(0)

    def _update_empty_state(self, key=None):
        for k in ("youtube", "social"):
            if key is not None and k != key:
                continue
            if getattr(self, f"{k}_items"):
                getattr(self, f"{k}_empty_label").pack_forget()
            else:
                getattr(self, f"{k}_empty_label").pack(fill="x")

    def _refresh_top_widget(self, key=None):
        for k in ("youtube", "social"):
            if key is not None and k != key:
                continue
            top = None
            for w in getattr(self, f"{k}_list_frame").pack_slaves():
                if w is not getattr(self, f"{k}_empty_label"):
                    top = w
                    break
            self._top_widgets[k] = top
            if k == "youtube":
                self._top_widget = top

    # ---------- adding / resolving ----------

    # ---- per-tab item collections --------------------------------------

    @property
    def items(self):
        return getattr(self, f"{self.current_tab()}_items")

    @property
    def rows(self):
        return getattr(self, f"{self.current_tab()}_rows")

    def _items_for(self, key):
        return getattr(self, f"{key}_items")

    def _rows_for(self, key):
        return getattr(self, f"{key}_rows")

    def _item_key(self, item):
        return getattr(item, "tab", None) or ("social" if item.fmt in ("mp4", "mp3") and item.url and SOCIAL_HOST_RE.match(item.url) else "youtube")

    # ---- adding / resolving --------------------------------------------

    def add_url(self, url, interactive=True, key=None):
        key = key or self.current_tab()
        url = url.strip()
        dup = self._find_duplicate(url, key)
        if dup is not None:
            if not interactive:
                return dup
            if messagebox.askyesno("Paste URL", f"{url} is already in the list.\nDownload it again?",
                                   parent=self, default=messagebox.YES):
                self._restart_item(dup)
                return dup
            return None
        whole_playlist = False
        if interactive and key == "youtube" and url_has_playlist_param(url):
            whole_playlist = messagebox.askyesno(
                "Information",
                "This video may be part of a playlist. Would you like to try to download the whole playlist?",
                parent=self, default=messagebox.YES)
        item = self._add_item(url, key=key)
        item.whole_playlist = whole_playlist
        self._pool.submit(self._resolve, item)
        return item

    def _find_duplicate(self, url, key=None):
        key = key or self.current_tab()
        vid = youtube_video_id(url) if key == "youtube" else None
        for it in self._items_for(key):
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

    def _add_item(self, url, entry=None, after=None, key=None):
        key = key or self.current_tab()
        if key == "social":
            fmt = self.settings.get("social_format", "mp4")
        else:
            fmt = "mp3"
        self._uid += 1
        self._item_number += 1
        item = DownloadItem(self._uid, self._item_number, url, fmt=fmt)
        item.tab = key
        self._items_for(key).append(item)
        self._build_row(item, after=after, key=key)
        self._update_empty_state(key)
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
            item.upload_date = info["upload_date"]
        thumbs = thumbnail_candidates(info)
        if thumbs:
            item.thumb_urls = thumbs
        if flat and info.get("url"):
            item.url = info["url"]
        if item.tab == "social":
            item.platform = social_platform(item.url)

    def _resolve(self, item):
        try:
            opts = {
                "quiet": True, "no_warnings": True, "skip_download": True,
                "extract_flat": "in_playlist" if item.tab == "youtube" else False,
                "noplaylist": not item.whole_playlist,
                "format": self._format_selector(item), "socket_timeout": 20,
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

            if item.tab == "youtube" and (info.get("_type") == "playlist" or info.get("entries") is not None):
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
                if item.tab == "social":
                    self._platform_hint(item, info)
                self._post(lambda: self._finish_single(item, info, size))
        except Exception as e:
            msg = short_error(e)
            self._post(lambda: self._fail_resolve(item, msg))

    def _platform_hint(self, item, info):
        plat = social_platform(item.url) or social_platform(str(info.get("webpage_url") or ""))
        if plat:
            item.platform = plat

    def _format_selector(self, item):
        if item.tab == "social" and item.fmt == "mp4":
            return "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b"
        return "bestaudio/best"

    def _fail_resolve(self, item, msg):
        if item.uid not in self._rows_for(item.tab):
            return
        self._handle_failure(item, msg, from_resolve=True)

    def _handle_failure(self, item, msg, from_resolve=False):
        if item.uid not in self._rows_for(item.tab) or item.cancel_requested:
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
        if item.uid not in self._rows_for(item.tab) or item.stage != "retrying" or item.cancel_requested:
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
                   and other.stage not in ("error", "cancelled") for other in self._items_for(item.tab))

    def _finish_single(self, item, info, size):
        if item.uid not in self._rows_for(item.tab):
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
        if item.uid not in self._rows_for("youtube"):
            return
        seen = {it.video_id for it in self._items_for("youtube")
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
                prev_sep = self._rows_for("youtube")[item.uid]["sep"]
            else:
                if vid in seen:
                    continue
                seen.add(vid)
                url = e.get("url") or f"https://www.youtube.com/watch?v={vid}"
                new_item = self._add_item(url, entry=e, after=prev_sep, key="youtube")
                prev_sep = self._rows_for("youtube")[new_item.uid]["sep"]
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
                if item.uid in self._rows_for(item.tab):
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
        outdir = self._outdir(item)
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
            if item.tab == "social":
                for cand in self._final_candidates(item, item.tempfile):
                    if cand.is_file():
                        item.filepath = str(cand)
                        break
            elif item.tempfile:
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

    def _outdir(self, item):
        if item.tab == "social":
            d = (self.settings.get("social_dir") or "").strip()
            if d:
                return Path(d).expanduser()
            return Path(self.settings["output_dir"]).expanduser() / "Social"
        return Path(self.settings["output_dir"]).expanduser()

    def _final_candidates(self, item, tempfile=None):
        outdir = self._outdir(item)
        ext = ".mp4" if item.fmt == "mp4" else ".mp3"
        cands = []
        if tempfile:
            t = Path(tempfile)
            cands.append(t.with_suffix(ext))
            cands.append(t)
        ep = self._expected_path(item)
        if ep:
            cands.append(ep)
        cands.append(outdir / f"{sanitize_filename(item.video_id or 'video')}{ext}")
        seen = []
        for c in cands:
            if c not in seen:
                seen.append(c)
        return seen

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
        ext = ".mp4" if item.tab == "social" and item.fmt == "mp4" else ".mp3"
        return self._outdir(item) / f"{stem}{ext}"

    def _ydl_opts(self, item):
        s = self.settings
        outdir = self._outdir(item)
        video_mode = item.tab == "social" and item.fmt == "mp4"
        if video_mode:
            pps = [{"key": "FFmpegMetadata", "add_metadata": True}]
            if s["embed_cover"]:
                pps.append({"key": "EmbedThumbnail"})
        else:
            q = s["quality"] if item.tab == "youtube" else (item.fmt if item.fmt in ("64", "128", "192", "256", "320") else s["quality"])
            pps = [
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": q},
                {"key": "FFmpegMetadata", "add_metadata": True},
            ]
            if s["embed_cover"]:
                pps.append({"key": "EmbedThumbnail"})
        opts = {
            "format": self._format_selector(item),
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
        if s["embed_cover"] and not video_mode:
            opts["writethumbnail"] = True
        if video_mode:
            opts["merge_output_format"] = "mp4"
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

    def _build_row(self, item, after=None, key=None):
        key = key or getattr(item, "tab", "youtube")
        parent = getattr(self, f"{key}_list_frame")
        empty_label = getattr(self, f"{key}_empty_label")
        top_widget = self._top_widgets.get(key)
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
            slaves = parent.pack_slaves()
            if after in slaves:
                idx = slaves.index(after)
                if idx + 1 < len(slaves):
                    anchor = slaves[idx + 1]
        elif top_widget is not None and top_widget.winfo_exists():
            anchor = top_widget
        if anchor is not None:
            row.pack(fill="x", padx=6, before=anchor)
            sep.pack(fill="x", padx=6, before=anchor)
        else:
            row.pack(fill="x", padx=6)
            sep.pack(fill="x", padx=6)
        if after is None:
            self._top_widgets[key] = row
            if key == "youtube":
                self._top_widget = row

        getattr(self, f"{key}_rows")[item.uid] = {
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
        key = getattr(item, "tab", "youtube")
        item.cancel_requested = True
        item.restart_pending = False
        item.pause_event.clear()
        w = getattr(self, f"{key}_rows").pop(item.uid, None)
        if w:
            w["row"].destroy()
            w["sep"].destroy()
        items = getattr(self, f"{key}_items")
        if item in items:
            items.remove(item)
        self._refresh_top_widget(key)
        self._update_empty_state(key)

    def remove_all(self):
        key = self.current_tab()
        items = getattr(self, f"{key}_items")
        for it in list(items):
            it.cancel_requested = True
            it.restart_pending = False
            it.pause_event.clear()
            w = getattr(self, f"{key}_rows").pop(it.uid, None)
            if w:
                w["row"].destroy()
                w["sep"].destroy()
        items.clear()
        self._refresh_top_widget(key)
        self._update_empty_state(key)

    # ---------- menus / dialogs ----------

    def paste_from_clipboard(self):
        try:
            text = self.clipboard_get()
        except tk.TclError:
            text = ""
        key = self.current_tab()
        url = extract_youtube_url(text) if key == "youtube" else extract_social_url(text)
        if not url:
            url = extract_youtube_url(text) or extract_social_url(text)
            if url:
                key = "social" if SOCIAL_HOST_RE.match(url) else "youtube"
                try:
                    self.notebook.select(1 if key == "social" else 0)
                except Exception:
                    pass
            else:
                self._flash("No YouTube, TikTok, Instagram or Facebook link found in clipboard")
                return
        self.add_url(url, key=key)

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
        key = self.current_tab()
        for line in lines:
            url = extract_youtube_url(line) or extract_social_url(line)
            if url:
                self.add_url(url, interactive=False, key=key)
                count += 1
        self._flash(f"Added {count} link(s) from list" if count else "No supported links found in file")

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
        key = self.current_tab()
        if key == "social":
            d = Path(self.settings.get("social_dir") or DEFAULT_SETTINGS["social_dir"]).expanduser()
        else:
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
            "A local YouTube to MP3 and TikTok / Instagram / Facebook to MP4 or MP3 downloader "
            "built with yt-dlp and ffmpeg.\n\n"
            "YouTube tab: paste a video, playlist or channel link, pick the MP3 quality, and the "
            "files are saved to the output folder.\n\n"
            "Social tab: paste a TikTok, Instagram or Facebook link, pick MP4 video or MP3 audio, "
            "and files are saved to the Social output folder.\n\n"
            "Only download content you have the right to save.",
            parent=self)

    def apply_settings(self, new):
        old_conn = int(self.settings["connections"])
        self.settings.update(new)
        save_settings(self.settings)
        self.youtube_quality_var.set(quality_label(self.settings["quality"]))
        self.social_quality_var.set(quality_label(self.settings["social_format"]))
        if int(self.settings["connections"]) != old_conn:
            self._sem = threading.Semaphore(max(1, int(self.settings["connections"])))
        self._flash("Settings saved")

    def _on_quality_change(self, _event=None):
        self.settings["quality"] = quality_from_label(self.youtube_quality_var.get())
        save_settings(self.settings)

    def _on_format_change(self, key):
        label = getattr(self, f"{key}_quality_var").get()
        val = quality_from_label(label)
        if key == "social":
            self.settings["social_format"] = val
        else:
            self.settings["quality"] = val
        save_settings(self.settings)

    def _on_close(self):
        for it in list(self.youtube_items) + list(self.social_items):
            it.cancel_requested = True
            it.pause_event.clear()
        self._pool.shutdown(wait=False, cancel_futures=True)
        self.destroy()

    # ---------- periodic UI sync ----------

    def _sub_text(self, item):
        key = getattr(item, "tab", "youtube")
        q = self.settings["quality"]
        if key == "social" and item.fmt == "mp4":
            fmt_bit = "MP4"
            audio_only = False
        else:
            fmt_bit = f"{item.fmt if key == 'social' else q} kbps"
            audio_only = True
        stage = item.stage
        if stage == "resolving":
            return "Fetching video info…", MUTED
        if stage == "ready":
            dur = fmt_duration(item.duration)
            size = item.size
            if not size and item.duration and audio_only:
                try:
                    size = int(item.duration * int(q) * 1000 / 8)
                except ValueError:
                    size = None
            parts = [p for p in (dur, fmt_bit, f"~{fmt_size(size)} audio" if size and audio_only else (f"~{fmt_size(size)}" if size else "")) if p]
            return "  ·  ".join(parts), MUTED
        if stage == "queued":
            return "Queued", MUTED
        if stage == "downloading":
            parts = [fmt_bit]
            if item.speed:
                parts.append(fmt_speed(item.speed))
            if item.eta is not None:
                parts.append(f"ETA {fmt_eta(item.eta)}")
            return "  ·  ".join(parts), MUTED
        if stage == "paused":
            return f"Paused  ·  {fmt_bit}", "#b45309"
        if stage == "retrying":
            return truncate(f"Failed ({item.error}) - retrying {item.retries}/{RETRY_LIMIT}…", 56), "#b45309"
        if stage == "processing":
            return ("Merging to MP4…" if not audio_only else "Converting to MP3…"), MUTED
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
        w = self._rows_for(item.tab).get(item.uid)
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
        for key in ("youtube", "social"):
            items = getattr(self, f"{key}_items")
            left_lbl = getattr(self, f"{key}_status_left")
            right_lbl = getattr(self, f"{key}_status_right")
            total = len(items)
            done = sum(1 for i in items if i.stage == "done")
            active = sum(1 for i in items
                         if i.stage in ("queued", "downloading", "processing", "resolving", "retrying"))
            errors = sum(1 for i in items if i.stage == "error")
            if key == self.current_tab() and time.time() < self._flash_until:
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
            out = self.settings.get("social_dir") if key == "social" else self.settings["output_dir"]
            right = f"Output: {out}"
            sig = (left, right)
            cache = getattr(self, "_status_sigs", {})
            if cache.get(key) != sig:
                cache[key] = sig
                self._status_sigs = cache
                left_lbl.configure(text=left)
                right_lbl.configure(text=right)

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
            for key in ("youtube", "social"):
                for item in list(getattr(self, f"{key}_items")):
                    self._sync_item(item)
            self._sync_status()
        finally:
            self.after(120, self._tick)


def main():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
