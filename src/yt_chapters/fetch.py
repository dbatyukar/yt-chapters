"""Input stage: download the audio track with yt-dlp, or take a local media file."""
import shutil
import subprocess
import sys
from pathlib import Path

from .util import hms, log, read_json, slug, write_json

YTDLP = [sys.executable, "-m", "yt_dlp"]
UPDATE_HINT = ("yt-dlp often breaks when YouTube changes; update it with "
               "`install.sh --update` (or `pip install -U yt-dlp` in the same environment)")


def is_local(source):
    return Path(source).expanduser().is_file()


def input_id(source):
    """Folder name for the input: video id for URLs, sanitized file name for local files."""
    if is_local(source):
        return slug(Path(source).expanduser().stem)
    try:
        out = subprocess.run(YTDLP + ["--no-playlist", "--print", "id", source],
                             check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as e:
        sys.exit(f"yt-dlp could not resolve {source}:\n{e.stderr.strip()}\n{UPDATE_HINT}")
    return out.stdout.strip().splitlines()[-1]


def source_audio(d):
    files = [f for f in Path(d).glob("source.*") if not f.name.endswith(".json")]
    if not files:
        sys.exit(f"no source audio in {d}")
    return files[0]


def probe_duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True).stdout.strip()
    return float(out) if out and out != "N/A" else None


def stage_fetch(d, args):
    for f in d.glob("source.*"):
        f.unlink()
    if is_local(args.source):
        src = Path(args.source).expanduser().resolve()
        log(f"fetch: local file {src}")
        dst = d / f"source{src.suffix}"
        try:
            dst.symlink_to(src)
        except OSError:
            shutil.copy2(src, dst)
        meta = {"id": d.name, "title": src.stem, "duration": probe_duration(src),
                "webpage_url": None, "extractor_key": None, "description": "",
                "chapters": None, "local_path": str(src)}
    else:
        log("fetch: downloading audio track and metadata")
        try:
            subprocess.run(YTDLP + ["--no-playlist", "--no-progress", "-f", "bestaudio",
                                    "--write-info-json", "-o", str(d / "source.%(ext)s"),
                                    args.source], check=True)
        except subprocess.CalledProcessError:
            sys.exit(f"yt-dlp failed. {UPDATE_HINT}")
        info = read_json(d / "source.info.json")
        meta = {k: info.get(k) for k in (
            "id", "title", "uploader", "channel", "upload_date", "duration",
            "webpage_url", "extractor_key", "description", "chapters")}
    write_json(d / "meta.json", meta)
    log(f"fetch: {meta['title']!r}, {hms(meta['duration'] or 0)}")


def stage_audio(d, args):
    src = source_audio(d)
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-i", str(src), "-vn", "-ac", "1", "-ar", "16000"]
    if args.limit_minutes:
        cmd += ["-t", str(args.limit_minutes * 60)]
    log(f"audio: {src.name} -> audio16k.wav")
    subprocess.run(cmd + [str(d / "audio16k.wav")], check=True)
