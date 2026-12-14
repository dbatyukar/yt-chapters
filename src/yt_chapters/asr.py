"""Speech recognition stage: GigaAM long-form transcription with word timestamps."""
import os
import subprocess
import time

from .fetch import probe_duration
from .util import hms, log, srt_time, write_json


def gpu_report():
    try:
        free = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, check=True).stdout.splitlines()[0].split(",")
        apps = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory",
             "--format=csv,noheader"],
            capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, IndexError, subprocess.CalledProcessError):
        return
    log(f"asr: GPU free {free[0].strip()} / {free[1].strip()} MiB")
    for line in apps.splitlines():
        pid, name, mem = [x.strip() for x in line.split(",")[:3]]
        log(f"asr:   gpu user: {pid} {os.path.basename(name.split()[0])} {mem}")


def transcribe(model, wav, args):
    """transcribe_longform, halving the batch on CUDA out-of-memory."""
    import torch

    batch = args.asr_batch
    while True:
        try:
            return model.transcribe_longform(str(wav), word_timestamps=True,
                                             fr_batch_size=batch, language=args.language)
        except torch.cuda.OutOfMemoryError:
            torch.cuda.empty_cache()
            if batch == 1:
                raise SystemExit("asr: out of GPU memory even with batch 1; "
                                 "free some VRAM or use --device cpu") from None
            batch //= 2
            log(f"asr: out of GPU memory, retrying with batch {batch}")


def stage_asr(d, args):
    import gigaam
    import torch

    wav = d / "audio16k.wav"
    device = args.device
    if device == "auto":
        device = "cuda" if torch.cuda.is_available() else "cpu"
    if device == "cuda":
        gpu_report()
    log(f"asr: loading {args.asr_model} on {device}")
    model = gigaam.load_model(args.asr_model, device=device, fp16_encoder=device == "cuda")
    t0 = time.time()
    log("asr: transcribing (VAD + batched decoding)")
    result = transcribe(model, wav, args)
    if not isinstance(result, dict):
        result = {"raw": result}
    elapsed = time.time() - t0

    heads = {}
    for name, res in result.items():
        heads[name] = [
            {"start": round(s.start, 3), "end": round(s.end, 3), "text": s.text.strip(),
             "words": [[w.text, w.start, w.end] for w in (s.words or [])]}
            for s in res.segments
        ]
    audio_sec = probe_duration(wav) or 0.0
    write_json(d / "asr.json", {
        "model": args.asr_model, "language": args.language, "device": device,
        "audio_seconds": audio_sec, "asr_seconds": round(elapsed, 1), "heads": heads})

    for name, segs in heads.items():
        segs = [s for s in segs if s["text"]]
        (d / f"transcript.{name}.txt").write_text(
            "".join(f"[{hms(s['start'])}] {s['text']}\n" for s in segs))
        (d / f"transcript.{name}.srt").write_text("\n".join(
            f"{i}\n{srt_time(s['start'])} --> {srt_time(s['end'])}\n{s['text']}\n"
            for i, s in enumerate(segs, 1)))
    n = len(next(iter(heads.values())))
    log(f"asr: {n} segments, {hms(audio_sec)} audio in {elapsed:.0f}s "
        f"({audio_sec / max(elapsed, 1):.0f}x realtime)")
    del model
    if device == "cuda":
        torch.cuda.empty_cache()
    if not args.keep_wav:
        wav.unlink()

