"""yt-chapters: long podcast (YouTube URL or local file) -> transcript with timestamps
-> table of contents with topic intervals.

Every stage writes its outputs into the output folder and is skipped on rerun if
they already exist; --from STAGE forces that stage and everything after it.
"""
import argparse
import os
import shutil
import sys
from pathlib import Path

from . import __version__
from .util import load_env_file, log

STAGES = ["fetch", "audio", "asr", "topics", "merge"]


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
    g.add_argument("--until", choices=STAGES, default="merge", help="stop after this stage")
    g.add_argument("--limit-minutes", type=float,
                   help="process only the first N minutes (for a quick test)")
    g.add_argument("--keep-wav", action="store_true", help="keep audio16k.wav after ASR")
    g.add_argument("--md-lang", choices=["auto", "en", "ru"], default="auto",
                   help="language of topics.md labels (default: by the topic titles)")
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
    g.add_argument("--env-file", help="file with LLM_BASE_URL / LLM_API_KEY / LLM_MODEL")
    g.add_argument("--llm-base-url", help="e.g. https://api.openai.com/v1 [LLM_BASE_URL]")
    g.add_argument("--llm-api-key", help="prefer the env file: argv is visible in ps [LLM_API_KEY]")
    g.add_argument("--llm-model", help="[LLM_MODEL]")
    g.add_argument("--llm-timeout", type=float, default=900, help="seconds per request")
    g.add_argument("--llm-max-tokens", type=int, default=16384,
                   help="answer budget; doubled automatically if an answer is truncated")
    g.add_argument("--concurrency", type=int, default=1,
                   help="parallel LLM requests (raise for cloud APIs)")
    g.add_argument("--window-minutes", type=float, default=20)
    g.add_argument("--overlap-minutes", type=float, default=3)
    g.add_argument("--merge-group", type=int, default=30, help="topics per merge request")
    g.add_argument("--no-merge", action="store_true", help="skip the LLM merge pass")
    args = ap.parse_args(argv)

    if args.env_file:
        load_env_file(args.env_file)
    env = os.environ.get
    args.llm_base_url = args.llm_base_url or env("LLM_BASE_URL") or env("OPENAI_BASE_URL")
    args.llm_api_key = args.llm_api_key or env("LLM_API_KEY") or env("OPENAI_API_KEY")
    args.llm_model = args.llm_model or env("LLM_MODEL")
    return args


def check_tools():
    missing = [t for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
    if missing:
        sys.exit(f"required tools not found in PATH: {', '.join(missing)} "
                 "(install ffmpeg with your package manager)")


def main(argv=None):
    args = parse_args(argv)
    check_tools()
    # heavy modules are imported here so that --help and --version stay fast
    from .asr import stage_asr
    from .fetch import input_id, stage_audio, stage_fetch
    from .topics import stage_merge, stage_topics

    d = args.out
    if d is None:
        suffix = f"_{args.limit_minutes:g}m" if args.limit_minutes else ""
        d = Path.cwd() / f"{input_id(args.source)}{suffix}"
    d.mkdir(parents=True, exist_ok=True)
    log(f"output folder: {d}")

    done = {
        "fetch": lambda: (d / "meta.json").exists() and any(
            not f.name.endswith(".json") for f in d.glob("source.*")),
        "audio": lambda: (d / "audio16k.wav").exists() or (d / "asr.json").exists(),
        "asr": lambda: (d / "asr.json").exists(),
        "topics": lambda: (d / "topics" / "stitched.json").exists(),
        "merge": lambda: (d / "topics.json").exists(),
    }
    funcs = {"fetch": stage_fetch, "audio": stage_audio, "asr": stage_asr,
             "topics": stage_topics, "merge": stage_merge}
    forced = False
    for name in STAGES:
        forced = forced or name == args.from_stage
        args.force_stage = forced
        # once a stage reruns, everything downstream is stale
        if forced or not done[name]():
            if name == "asr" and not (d / "audio16k.wav").exists():
                stage_audio(d, args)
            funcs[name](d, args)
            forced = True
        else:
            log(f"{name}: up to date, skipped")
        if name == args.until:
            break
    log("done")


if __name__ == "__main__":
    main()
