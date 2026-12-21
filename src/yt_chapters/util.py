"""Small helpers shared by all stages: logging, time formatting, JSON files."""
import json
import os
import re
import time
from pathlib import Path


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def hms(sec):
    sec = int(round(sec))
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def parse_hms(s):
    """'HH:MM:SS', 'MM:SS' or 'SS' (fractions allowed) -> seconds."""
    parts = [float(p) for p in str(s).strip().split(":")]
    if not 1 <= len(parts) <= 3:
        raise ValueError(f"bad timestamp: {s!r}")
    sec = 0.0
    for p in parts:
        sec = sec * 60 + p
    return sec


def srt_time(sec):
    ms = int(round(sec * 1000))
    return (f"{ms // 3600000:02d}:{ms % 3600000 // 60000:02d}:"
            f"{ms % 60000 // 1000:02d},{ms % 1000:03d}")


def write_json(path, data):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    tmp.replace(path)


def read_json(path):
    return json.loads(Path(path).read_text())


def read_env_file(path):
    """KEY=VALUE lines (blank lines and # comments skipped) as a dict."""
    out = {}
    for line in Path(path).expanduser().read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip("'\"")
    return out


def load_env_file(path):
    """KEY=VALUE lines into os.environ; variables already set win."""
    for k, v in read_env_file(path).items():
        os.environ.setdefault(k, v)


def extract_json(text):
    """First JSON object in an LLM answer, ignoring <think> blocks and code fences."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    m = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S)
    if m:
        text = m.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object found")
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError as e:
        raise ValueError(str(e)) from None


def slug(name):
    """Filesystem-safe folder name for a local input file."""
    return re.sub(r"[^\w.-]+", "_", name, flags=re.U).strip("._") or "input"
