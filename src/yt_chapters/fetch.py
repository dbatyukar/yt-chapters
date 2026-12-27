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
            "use your browser's YouTube login: --cookies-from-browser firefox")
LOGIN_HINT = ("YouTube shows this video only to a signed-in account (for age-restricted ones, "
              "an account with a confirmed age). Use your browser's YouTube login: "
              "--cookies-from-browser firefox")
YOUTUBE_ID = re.compile(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|live/|embed/)|youtu\.be/)"
                        r"([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])")


def hint(stderr):
    if "confirm you" in stderr and "not a bot" in stderr:
        return BOT_HINT
    return LOGIN_HINT if needs_login(stderr) else UPDATE_HINT


def needs_login(stderr):
    """yt-dlp failed because the site wants a signed-in user (age, bot check, members only)."""
    return any(line.startswith("ERROR") and ("--cookies" in line or "Sign in" in line
                                             or "channel's members" in line)
               for line in stderr.splitlines())


def ytdlp(args, opts, capture=False):
    """Run yt-dlp; returns its stdout (if capture). Exits with a hint on failure.

    Browser cookies (--cookies-from-browser) are used only in a second attempt, after the
    site has asked to sign in, so ordinary downloads are not tied to the user's account.
    """
    browser = getattr(opts, "cookies_from_browser", None)
    code, out, err = run_ytdlp(args, opts, capture)
    if code and browser and needs_login(err):
        log(f"fetch: sign-in required, trying again with cookies from {browser.split(':')[0]}")
        code, out, err = run_ytdlp(["--cookies-from-browser", browser] + args, opts, capture)
    if code:
        shown = f":\n{err}" if capture else "."  # without capture it is on screen already
        sys.exit(f"yt-dlp failed{shown}\n{hint(err)}")
    return out


def run_ytdlp(args, opts, capture):
    """One yt-dlp run: (exit code, stdout if capture, stderr). stderr is shown as it comes."""
    proxy = ["--proxy", opts.proxy] if getattr(opts, "proxy", None) else []
    p = subprocess.Popen(YTDLP + proxy + args, text=True, stderr=subprocess.PIPE,
                         stdout=subprocess.PIPE if capture else None)
    err = []
    for line in p.stderr:
        err.append(line)
        if not capture:
            sys.stderr.write(line)
    out = p.stdout.read() if capture else ""
    return p.wait(), out, "".join(err).strip()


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


def missing_seconds(seconds, meta, limit_minutes=None):
    """How much of the media is missing from `seconds` of audio; 0 if it is (almost) all there."""
    expected = meta.get("duration") or 0
    if limit_minutes:
        expected = min(expected, limit_minutes * 60)
    missing = expected - seconds
    return missing if missing > max(2, min(30, expected * 0.1)) else 0


def saved_audio_is_short(folder, args):
    """The audio or the transcript kept in `folder` covers only a part of a downloaded video."""
    if not (folder / "meta.json").exists():
        return False
    meta = read_json(folder / "meta.json")
    if not meta.get("webpage_url"):  # a local file cannot be downloaded again
        return False
    lengths = []
    if (folder / "asr.json").exists():
        with open(folder / "asr.json") as fh:
            m = re.search(r'"audio_seconds": ([\d.]+)', fh.read(512))  # written near the top
        if m:
            lengths.append(float(m.group(1)))
    if (folder / "audio16k.wav").exists():
        lengths.append(probe_duration(folder / "audio16k.wav") or 0)
    for seconds in lengths:
        if missing_seconds(seconds, meta, args.limit_minutes):
            log(f"saved audio is incomplete: {hms(seconds)} of {hms(meta['duration'])}, "
                "starting again from the download")
            return True
    return False


def convert_audio(d, args):
    """source.* -> audio16k.wav; returns its length in seconds."""
    src = source_audio(d)
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-i", str(src), "-vn", "-ac", "1", "-ar", "16000"]
    if args.limit_minutes:
        cmd += ["-t", str(args.limit_minutes * 60)]
    log(f"audio: {src.name} -> audio16k.wav")
    subprocess.run(cmd + [str(d / "audio16k.wav")], check=True)
    return probe_duration(d / "audio16k.wav") or 0


def stage_audio(d, args):
    """Convert the audio and compare its length with the video's: a download can end early
    without an error. A short one is downloaded once more, then the run stops."""
    seconds = convert_audio(d, args)
    meta = read_json(d / "meta.json")
    if not missing_seconds(seconds, meta, args.limit_minutes):
        return
    if is_local(args.source):
        log(f"audio: warning: the audio track is {hms(seconds)} long, "
            f"the file is {hms(meta['duration'])}")
        return
    log(f"audio: got only {hms(seconds)} of {hms(meta['duration'])}, downloading again")
    stage_fetch(d, args)
    seconds = convert_audio(d, args)
    meta = read_json(d / "meta.json")
    if missing_seconds(seconds, meta, args.limit_minutes):
        sys.exit(f"audio is incomplete after two downloads: {hms(seconds)} of "
                 f"{hms(meta['duration'])}. Try again later; if the video really has less "
                 "sound than picture, download it yourself and give the file instead of the URL")
