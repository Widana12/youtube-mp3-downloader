#!/usr/bin/env python3
"""Download YouTube audio as MP3 files using yt-dlp + ffmpeg."""

import argparse
import shutil
import sys
from pathlib import Path

import yt_dlp

ROOT = Path(__file__).resolve().parent


def find_ffmpeg() -> str | None:
    local_bin = ROOT / "bin"
    if (local_bin / "ffmpeg.exe").is_file() or (local_bin / "ffmpeg").is_file():
        return str(local_bin)
    return shutil.which("ffmpeg")


def build_options(outdir: Path, quality: str, ffmpeg: str, playlist: bool, thumbnail: bool) -> dict:
    postprocessors = [
        {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": quality},
        {"key": "FFmpegMetadata", "add_metadata": True},
    ]
    opts = {
        "format": "bestaudio/best",
        "outtmpl": {"default": str(outdir / "%(title)s.%(ext)s")},
        "postprocessors": postprocessors,
        "ffmpeg_location": ffmpeg,
        "noplaylist": not playlist,
        "ignoreerrors": True,
        "consoletitle": False,
    }
    if thumbnail:
        postprocessors.append({"key": "EmbedThumbnail"})
        opts["writethumbnail"] = True
    return opts


def main() -> int:
    parser = argparse.ArgumentParser(description="Download YouTube audio as MP3 files.")
    parser.add_argument("urls", nargs="+", metavar="URL", help="YouTube video or playlist URL(s)")
    parser.add_argument(
        "-o", "--output", default=str(ROOT / "downloads"),
        help="output folder (default: downloads folder next to this script)",
    )
    parser.add_argument(
        "-q", "--quality", choices=["128", "192", "256", "320"], default="192",
        help="MP3 bitrate in kbps (default: 192)",
    )
    parser.add_argument("--no-thumbnail", action="store_true", help="do not embed the video thumbnail as cover art")
    parser.add_argument("--playlist", action="store_true", help="if a URL belongs to a playlist, download the whole playlist")
    args = parser.parse_args()

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        print("ffmpeg not found. Put ffmpeg in the 'bin' folder next to this script or install it on PATH.", file=sys.stderr)
        return 2

    outdir = Path(args.output).expanduser().resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    opts = build_options(outdir, args.quality, ffmpeg, args.playlist, not args.no_thumbnail)

    finished: set[str] = set()

    def on_progress(d: dict) -> None:
        if d.get("status") == "finished":
            finished.add(d.get("filename"))

    opts["progress_hooks"] = [on_progress]

    failed = 0
    with yt_dlp.YoutubeDL(opts) as ydl:
        for url in args.urls:
            if ydl.download([url]) != 0:
                failed += 1

    print(f"\nDone: {len(finished)} file(s) saved to {outdir}")
    if failed:
        print(f"{failed} URL(s) failed - see errors above.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
