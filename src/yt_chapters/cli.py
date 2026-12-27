"""yt-chapters: long podcast (YouTube URL or local file) -> transcript with timestamps
-> table of contents with topic intervals.

Every stage writes its outputs into the output folder and is skipped on rerun if
they already exist; --from STAGE forces that stage and everything after it.
"""
import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from . import __version__
from .llm import usage_line
from .util import load_env_file, log, read_env_file

STAGES = ["fetch", "audio", "asr", "topics", "merge", "text"]
# everything the stages create besides topics.md / topics.json; removed after a full run
INTERMEDIATE_FILES = ["source.*", "audio16k.wav", "transcript.*", "*.tmp"]
INTERMEDIATE_DIRS = ["llm"]
# small and costly to redo: kept in .cache after cleanup, so adding --text later or
# changing the LLM needs neither a new download nor speech recognition
CACHED = ["meta.json", "asr.json", "topics", "text"]
CACHE_DIR = ".cache"


def read_limits(values, where):
    """LLM_CONCURRENCY and LLM_RPM from `values` as numbers (None if not set).

    Raises ValueError naming `where` for anything that is not a usable number.
    """
    out = []
    for name, kind, lowest in (("LLM_CONCURRENCY", int, 1), ("LLM_RPM", float, 0)):
        raw = values.get(name)
        try:
            v = kind(raw) if raw else None
        except ValueError:
            v = -1
        if v is not None and not v >= lowest:
            raise ValueError(f"{where}: bad {name}={raw}")
        out.append(v)
    return out


def parse_args(argv=None):
    ap = argparse.ArgumentParser(prog="yt-chapters", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source",
                    help="video URL (anything yt-dlp supports) or a local audio/video file")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    g = ap.add_argument_group("output and stages")
    g.add_argument("--out", type=Path,
                   help="output folder (default: ./<video id or file name>[_<N>m])")
    g.add_argument("--from", dest="from_stage", choices=STAGES,
                   help="force this stage and all later ones")
    g.add_argument("--until", choices=STAGES, default="text", help="stop after this stage")
    g.add_argument("--limit-minutes", type=float,
                   help="process only the first N minutes (for a quick test)")
    g.add_argument("--json", action="store_true",
                   help="also keep topics.json (machine-readable topics)")
    g.add_argument("--debug", action="store_true",
                   help="keep all intermediate files: audio, transcripts, LLM requests and answers")
    g.add_argument("--text", action="store_true",
                   help="add the full text to topics.md: the transcript of every topic "
                        "edited by the LLM into readable prose (long: as much output as input)")
    g.add_argument("--hide-filler", action="store_true",
                   help="leave ads, donations, greetings and technical breaks out of topics.md")
    g.add_argument("--md-lang", choices=["auto", "en", "ru"], default="auto",
                   help="language of topics.md labels (default: by the topic titles)")
    g = ap.add_argument_group("download")
    g.add_argument("--proxy", help="proxy for yt-dlp, e.g. socks5h://127.0.0.1:1080 [YT_PROXY]")
    g.add_argument("--cookies-from-browser", metavar="BROWSER",
                   help="browser whose YouTube login to use, only for videos that require "
                        "signing in, e.g. firefox [YT_COOKIES_FROM_BROWSER]")
    g.add_argument("--ssh-proxy", metavar="HOST",
                   help="download through an SSH server: a host from ~/.ssh/config or "
                        "\"user@host -p PORT -i KEY\" (opens ssh -D for the run) [YT_SSH_PROXY]")
    g = ap.add_argument_group("speech recognition")
    g.add_argument("--asr-model", default="v4_rnnt", help="GigaAM model name (default: v4_rnnt)")
    g.add_argument("--asr-batch", type=int, default=8,
                   help="segments per batch; halved automatically on GPU out-of-memory")
    g.add_argument("--device", choices=["auto", "cuda", "cpu"], default="auto")
    g.add_argument("--language", default=None,
                   help="language tag for the model, e.g. ru or en (default: auto)")
    g.add_argument("--text-head", default="e2e", choices=["e2e", "raw"],
                   help="transcript given to the LLM: e2e (punctuated) or raw")
    g = ap.add_argument_group("LLM (any OpenAI-compatible API)")
    g.add_argument("--env-file", help="file with LLM_BASE_URL / LLM_API_KEY / LLM_MODEL and, "
                   "if needed, LLM_CONCURRENCY / LLM_RPM; command-line options win")
    g.add_argument("--llm-base-url", help="e.g. https://api.openai.com/v1 [LLM_BASE_URL]")
    g.add_argument("--llm-api-key", help="prefer the env file: argv is visible in ps [LLM_API_KEY]")
    g.add_argument("--llm-model", help="[LLM_MODEL]")
    g.add_argument("--llm-timeout", type=float, default=900,
                   help="seconds without any data from the server before a request fails "
                        "(answers are streamed, so a long answer is not cut while it comes)")
    g.add_argument("--fallback-env-file", metavar="FILE",
                   help="a second LLM (same format as --env-file) for requests the first one "
                        "fails with API errors or timeouts [LLM_FALLBACK_ENV_FILE]")
    g.add_argument("--fallback-after", type=int, default=2, metavar="N",
                   help="API errors in a row before a request goes to the fallback (default 2); "
                        "after 3 such requests in a row the first LLM is dropped for the run")
    g.add_argument("--llm-no-thinking", action="store_true",
                   help="ask a reasoning model (Qwen and alike) not to think before answering: "
                        "several times faster; how much worse depends on the model")
    g.add_argument("--llm-max-tokens", type=int, default=16384,
                   help="answer budget; doubled automatically if an answer is truncated")
    g.add_argument("--concurrency", type=int,
                   help="parallel LLM requests for topic windows and --text pieces, default 1 "
                        "(raise for cloud APIs) [LLM_CONCURRENCY]")
    g.add_argument("--rpm", type=float,
                   help="at most this many LLM requests per minute, retries included "
                        "(for APIs with a rate limit); 0 = no limit [LLM_RPM]")
    g.add_argument("--whole", action="store_true",
                   help="segment the whole transcript in one request, without windows and "
                        "the merge pass, if it fits the context the server reports")
    g.add_argument("--window-minutes", type=float, default=20)
    g.add_argument("--overlap-minutes", type=float, default=3)
    g.add_argument("--merge-group", type=int, default=30, help="topics per merge request")
    g.add_argument("--no-merge", action="store_true", help="skip the LLM merge pass")
    g.add_argument("--no-outline", action="store_true",
                   help="skip the top-level outline (large parts and YouTube chapters)")
    args = ap.parse_args(argv)

    if args.env_file:
        load_env_file(args.env_file)
    env = os.environ.get
    args.llm_base_url = args.llm_base_url or env("LLM_BASE_URL") or env("OPENAI_BASE_URL")
    args.llm_api_key = args.llm_api_key or env("LLM_API_KEY") or env("OPENAI_API_KEY")
    args.llm_model = args.llm_model or env("LLM_MODEL")
    args.fallback_env_file = args.fallback_env_file or env("LLM_FALLBACK_ENV_FILE")
    args.llm_fallback = None
    if args.fallback_env_file:
        fb = read_env_file(args.fallback_env_file)
        if not (fb.get("LLM_BASE_URL") and fb.get("LLM_MODEL")):
            ap.error(f"{args.fallback_env_file}: needs LLM_BASE_URL and LLM_MODEL")
        args.llm_fallback = fb
    try:
        concurrency, rpm = read_limits(os.environ, args.env_file or "environment")
        if args.llm_fallback:
            fb["LLM_CONCURRENCY"], fb["LLM_RPM"] = read_limits(fb, args.fallback_env_file)
    except ValueError as e:
        ap.error(str(e))
    # `is None`, not `or`: --rpm 0 must switch off the limit from the file
    args.concurrency = args.concurrency if args.concurrency is not None else concurrency or 1
    args.rpm = args.rpm if args.rpm is not None else rpm
    if args.concurrency < 1 or (args.rpm or 0) < 0:
        ap.error("--concurrency must be at least 1 and --rpm must not be negative")
    args.proxy = args.proxy or env("YT_PROXY")
    args.cookies_from_browser = args.cookies_from_browser or env("YT_COOKIES_FROM_BROWSER")
    args.ssh_proxy = args.ssh_proxy or env("YT_SSH_PROXY")
    return args


def check_tools():
    missing = [t for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
    if missing:
        sys.exit(f"required tools not found in PATH: {', '.join(missing)} "
                 "(install ffmpeg with your package manager)")


def cleanup(d, keep_json):
    """Remove what the stages created, leaving topics.md (and topics.json if asked);
    the small CACHED files move to .cache.

    Only known names are touched: --out may point at a folder with other files.
    """
    for pattern in INTERMEDIATE_FILES:
        for f in d.glob(pattern):
            f.unlink()
    for name in INTERMEDIATE_DIRS:
        shutil.rmtree(d / name, ignore_errors=True)
    if not keep_json:
        (d / "topics.json").unlink(missing_ok=True)
    cache = d / CACHE_DIR
    shutil.rmtree(cache, ignore_errors=True)
    cache.mkdir()
    for name in CACHED:
        if (d / name).exists():
            (d / name).rename(cache / name)


def restore_cache(d):
    """Bring back what cleanup put into .cache (an unfinished run's own files win)."""
    cache = d / CACHE_DIR
    if not cache.is_dir():
        return
    for name in CACHED:
        if (cache / name).exists() and not (d / name).exists():
            (cache / name).rename(d / name)
    shutil.rmtree(cache, ignore_errors=True)


def asr_matches(d, args):
    """asr.json exists and was made with the model and language asked for now."""
    f = d / "asr.json"
    if not f.exists():
        return False
    with open(f) as fh:
        head = fh.read(512)  # "model" and "language" are written first
    return (f'"model": "{args.asr_model}"' in head
            and f'"language": {json.dumps(args.language)}' in head)


def already_done(d, args):
    """A previous run finished and was cleaned up: nothing to resume from, nothing to do."""
    md = d / "topics.md"
    return (not args.from_stage and args.until == "text"
            and md.exists() and not (d / "asr.json").exists()
            and (not args.json or (d / "topics.json").exists())
            and not (args.text and not has_text(md)))


def has_source(d):
    return any(not f.name.endswith(".json") for f in d.glob("source.*"))


def has_text(md):
    from .topics import LABELS
    content = md.read_text()
    return any(f"\n## {lb['text']}\n" in content for lb in LABELS.values())


def main(argv=None):
    args = parse_args(argv)
    check_tools()
    # heavy modules are imported here so that --help and --version stay fast
    from .asr import stage_asr
    from .fetch import (
        input_id,
        is_local,
        saved_audio_is_short,
        stage_audio,
        stage_fetch,
        start_ssh_proxy,
    )
    from .text import stage_text
    from .topics import stage_merge, stage_topics

    if args.ssh_proxy and not is_local(args.source):
        args.proxy = start_ssh_proxy(args.ssh_proxy)
    d = args.out
    if d is None:
        suffix = f"_{args.limit_minutes:g}m" if args.limit_minutes else ""
        d = Path.cwd() / f"{input_id(args.source, args)}{suffix}"
    d.mkdir(parents=True, exist_ok=True)
    log(f"output folder: {d}")
    short = saved_audio_is_short(d / CACHE_DIR, args) or saved_audio_is_short(d, args)
    if already_done(d, args) and not short:
        log("topics.md is already there; use --from topics to redo it")
        return
    restore_cache(d)

    # fetch/audio/asr are skipped when their output exists; topics and merge always run
    # and reuse their own LLM caches, keyed by a fingerprint of their inputs
    done = {
        "fetch": lambda: (d / "meta.json").exists() and (asr_matches(d, args)
                                                         or has_source(d)),
        "audio": lambda: (d / "audio16k.wav").exists() or (d / "asr.json").exists(),
        "asr": lambda: asr_matches(d, args),
        "topics": lambda: False,
        "merge": lambda: False,
        "text": lambda: False,
    }
    funcs = {"fetch": stage_fetch, "audio": stage_audio, "asr": stage_asr,
             "topics": stage_topics, "merge": stage_merge, "text": stage_text}
    first_forced = STAGES.index(args.from_stage) if args.from_stage else len(STAGES)
    stale = short  # everything made from incomplete audio is redone, whatever --from says
    for i, name in enumerate(STAGES):
        args.force_stage = i >= first_forced
        # once fetch/audio/asr reruns, the ones after it are stale too
        if args.force_stage or stale or not done[name]():
            # the source may be gone (only .cache kept): fetch it again when it is needed
            if name in ("audio", "asr") and not has_source(d):
                stage_fetch(d, args)
            if name == "asr" and not (d / "audio16k.wav").exists():
                stage_audio(d, args)
            funcs[name](d, args)
            stale = True
        else:
            log(f"{name}: up to date, skipped")
        if name == args.until:
            break
    # intermediates stay after a partial run (--until) or a failure, so a rerun resumes
    if args.until == "text" and not args.debug:
        cleanup(d, keep_json=args.json)
    if usage_line():
        log(usage_line())
    log(f"done: {d / 'topics.md'}" if args.until in ("merge", "text") else "done")


if __name__ == "__main__":
    main()
