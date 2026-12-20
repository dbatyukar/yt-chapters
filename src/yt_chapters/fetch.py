"""Input stage: download the audio track with yt-dlp, or take a local media file."""
import atexit
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from .util import hms, log, read_json, slug, write_json

YTDLP = [sys.executable, "-m", "yt_dlp"]
UPDATE_HINT = ("yt-dlp often breaks when YouTube changes; update it with "
               "`install.sh --update` (or `pip install -U yt-dlp` in the same environment)")
BOT_HINT = ("YouTube asks this IP address to sign in (too many downloads from it, maybe by "
            "others behind the same address). Wait a few hours, or download through another "
            "address: --ssh-proxy HOST (an SSH server you can log in to) or --proxy URL, or "
            "give yt-dlp your browser cookies: `--cookies-from-browser firefox` in "
            "~/.config/yt-dlp/config")
YOUTUBE_ID = re.compile(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|live/|embed/)|youtu\.be/)"
                        r"([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])")


def hint(stderr):
    return BOT_HINT if "confirm you" in stderr and "not a bot" in stderr else UPDATE_HINT


def ytdlp(args, opts, capture=False):
    """Run yt-dlp; returns its stdout (if capture). Exits with a hint on failure.

    stderr is shown as it comes and kept to choose the hint.
    """
    proxy = ["--proxy", opts.proxy] if getattr(opts, "proxy", None) else []
    p = subprocess.Popen(YTDLP + proxy + args, text=True, stderr=subprocess.PIPE,
                         stdout=subprocess.PIPE if capture else None)
    err = []
    for line in p.stderr:
        err.append(line)
        if not capture:
            sys.stderr.write(line)
    out = p.stdout.read() if capture else ""
    if p.wait():
        text = "".join(err).strip()
        shown = f":\n{text}" if capture else "."  # without capture it is on screen already
        sys.exit(f"yt-dlp failed{shown}\n{hint(text)}")
    return out


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_ssh_proxy(dest):
    """SOCKS proxy through an SSH server (`ssh -D`); returns the proxy URL for yt-dlp.

    `dest` is what you would give ssh: a host from ~/.ssh/config, or user@host with
    options, e.g. "root@203.0.113.5 -p 2222 -i ~/.ssh/vps".
    """
    port = free_port()
    cmd = (["ssh", "-N", "-D", f"127.0.0.1:{port}", "-o", "ExitOnForwardFailure=yes",
            "-o", "BatchMode=yes", "-o", "ServerAliveInterval=30"]
           + [str(Path(a).expanduser()) if a.startswith("~") else a for a in shlex.split(dest)])
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL)
    atexit.register(p.terminate)
    for _ in range(60):
        if p.poll() is not None:
            sys.exit(f"ssh proxy failed to start: {' '.join(cmd)}")
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            log(f"proxy: downloads go through ssh {shlex.split(dest)[0]}")
            return f"socks5h://127.0.0.1:{port}"
        except OSError:
            time.sleep(0.5)
    sys.exit("ssh proxy did not open its port in 30 s")


def is_local(source):
    return Path(source).expanduser().is_file()


def input_id(source, opts=None):
    """Folder name for the input: video id for URLs, sanitized file name for local files.

    YouTube ids are read from the URL; other sites are asked through yt-dlp.
    """
    if is_local(source):
        return slug(Path(source).expanduser().stem)
    m = YOUTUBE_ID.search(source)
    if m:
        return m.group(1)
    return ytdlp(["--no-playlist", "--print", "id", source], opts, capture=True
                 ).strip().splitlines()[-1]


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
        ytdlp(["--no-playlist", "--no-progress", "-f", "bestaudio", "--write-info-json",
               "-o", str(d / "source.%(ext)s"), args.source], args)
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
