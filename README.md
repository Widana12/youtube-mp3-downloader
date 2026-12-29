# YouTube MP3 Downloader

A personal YouTube → MP3 downloader for Windows: a Tkinter desktop app (modeled on DW Free YouTube To MP3 Converter) and a small CLI, powered by [yt-dlp](https://github.com/yt-dlp/yt-dlp) and ffmpeg.

## Download (Windows exe)

Grab the standalone build from the Releases page: [YouTube-MP3-Downloader.exe (v1.0)](https://github.com/Widana12/youtube-mp3-downloader/releases/download/v1.0/YouTube-MP3-Downloader.exe) — no install needed, just download and double-click. (The exe is not committed to the repo because it is over GitHub's 100 MB file limit.)

## Features

- Two tabs in one window: **YouTube MP3** and **TikTok / Instagram / Facebook**
- YouTube tab: paste YouTube video, playlist, or channel links (button or Ctrl+V) and save them as MP3 (64-320 kbps)
- Social tab: paste TikTok, Instagram or Facebook links and save them as MP4 video or MP3 audio
- New links are added to the top of the list of the active tab
- Per-item thumbnail, title, duration, size, progress, speed and ETA
- Pause / resume / cancel, remove, and "Open" finished files
- Duplicate-link and "video is part of a playlist" prompts
- Auto-download after resolving, automatic retry on failure (up to 3 attempts)
- Skip already-downloaded files, embed cover art and metadata, configurable file name (prefix, suffix, numbering, date, separator)
- Options dialog: General / Output / File name / Network / Advanced (proxy, cookies from browser, connections, playlist limit, default social format and output folder)
- Standalone `YouTube MP3 Downloader.exe` build via PyInstaller (bundles Python, yt-dlp and ffmpeg)

## Social links (TikTok / Instagram / Facebook)

Open the **TikTok / Instagram / Facebook** tab, pick MP4 (video + audio) or an MP3 bitrate, then paste a link or click **Paste**. Files go to the *Social tab output folder* set in Options > Output (default: `<output folder>\Social`).

Private or age-restricted posts need a logged-in session: choose your browser in Options > Advanced so yt-dlp can read its cookies.

## Usage

### GUI (exe or source)

The release exe is fully self-contained (Python, yt-dlp and ffmpeg/ffprobe are bundled inside) — just run `YouTube MP3 Downloader.exe`. No `bin\` folder or ffmpeg install is needed.

Only when running from source: put `ffmpeg.exe` and `ffprobe.exe` in a `bin\` folder next to `ytmp3_gui.py` (or have ffmpeg on PATH).

Run from source:

```
pip install -r requirements.txt
python ytmp3_gui.py
```

Build the exe (onefile, windowed):

```
pip install pyinstaller
pyinstaller --noconfirm --clean "YouTube MP3 Downloader.spec"
```

Output goes to `dist\YouTube MP3 Downloader.exe`. Settings (`settings.json`) and the default `downloads\` folder live next to the exe.

### CLI

```
python ytmp3.py URL [URL ...] [-o OUTPUT_DIR] [-q {128,192,256,320}] [--no-thumbnail] [--playlist]
```

## Requirements

- Windows 10/11
- Python 3.10+ (source / CLI) — the exe needs none
- yt-dlp, Pillow (`requirements.txt`)
- ffmpeg + ffprobe (https://www.gyan.dev/ffmpeg/builds/ — essentials build) — only for running from source or building the exe; the release exe bundles them. The build expects them in `bin\`

## Project layout

| File | Purpose |
| --- | --- |
| `ytmp3_gui.py` | Tkinter desktop application |
| `ytmp3.py` | Command-line downloader |
| `ytmp3.bat` | Dev launcher (runs the GUI from `.venv`) |
| `YouTube MP3 Downloader.spec` | PyInstaller build spec |
| `bin/` | Local ffmpeg/ffprobe (not committed) |
| `downloads/` | Default output folder (not committed) |

Downloading content from YouTube is subject to YouTube's Terms of Service; use this tool only for content you are allowed to download.
