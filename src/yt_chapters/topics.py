"""Topic stages: per-window LLM segmentation, stitching, merge pass, markdown output."""
import bisect
import concurrent.futures as cf
import re
import shutil

from .llm import LLM
from .util import hms, log, parse_hms, read_json, write_json

PASS1_SYSTEM = """You segment podcast transcripts into topics.
You get a fragment of an automatic speech-recognition transcript; each line starts with
its timestamp [HH:MM:SS]. Recognition errors are possible; infer meaning from context.

Split the fragment into consecutive thematic intervals: a new interval starts where the
conversation moves to a different subject. Typical interval is 3-15 minutes; do not create
intervals shorter than ~2 minutes unless the subject clearly changes. Intervals must cover
the fragment from its first to its last line without gaps or overlaps, and each "start"
must be a timestamp copied from a transcript line.

Write "title" (up to ~10 words) and "summary" (1-2 sentences: what was said, key claims,
names) in the language of the transcript.

Reply with JSON only:
{"topics": [{"start": "HH:MM:SS", "end": "HH:MM:SS", "title": "...", "summary": "..."}]}"""

MERGE_SYSTEM = """You edit a table of contents of a long podcast.
You get topic intervals produced independently for consecutive fragments of the
transcript. Neighbouring entries may describe the same subject because a fragment
boundary cut through it.

Produce the final table of contents:
- merge neighbouring entries that are about the same subject (take the earliest start,
  write a combined title and summary);
- keep entries that are genuinely different subjects separate; do not merge just to
  shorten the list;
- keep the original start timestamps (copy them exactly), keep chronological order;
- make titles consistent in style, concise and specific (avoid generic ones like
  "Discussion" or "Continuation").
Write in the language of the input.

Reply with JSON only:
{"topics": [{"start": "HH:MM:SS", "title": "...", "summary": "..."}]}"""

CARRIED_NOTE = """
The first entry is the end of the already-edited previous part: keep its start, output
it first, merge following entries into it only if they continue the same subject.
"""

LABELS = {
    "en": {"topics": "Topics", "chapters": "Author's chapters", "kept":
           "{n} of {m} merge parts were rejected and are shown as stitched"},
    "ru": {"topics": "Темы", "chapters": "Главы автора", "kept":
           "{n} из {m} частей сводки отклонены, показаны без сводки"},
}


def text_segments(d, head):
    heads = read_json(d / "asr.json")["heads"]
    if head not in heads:
        head = next(iter(heads))
    return [s for s in heads[head] if s["text"]]


def make_windows(total, window, overlap):
    """[(start, end, core_start, core_end)] in seconds; the cores tile [0, total] exactly."""
    if overlap >= window:
        raise ValueError("overlap must be smaller than the window")
    step = window - overlap
    wins, s = [], 0.0
    while True:
        e = min(s + window, total)
        wins.append([s, e])
        if e >= total:
            break
        s += step
    out = []
    for i, (s, e) in enumerate(wins):
        cs = 0.0 if i == 0 else s + overlap / 2
        ce = total if i == len(wins) - 1 else e - overlap / 2
        out.append((s, e, cs, ce))
    return out


def snap(sec, starts):
    """Nearest value in the sorted list `starts` (segment start times)."""
    i = bisect.bisect_left(starts, sec)
    near = starts[max(0, i - 1):i + 1]
    return min(near, key=lambda x: abs(x - sec))


def stitch(windows, starts):
    """Combine per-window topics: each window owns the topics starting inside its core.

    windows: [((s, e, core_start, core_end), [topic, ...]), ...]
    """
    out = []
    for i, ((_, _, cs, ce), topics) in enumerate(windows):
        for t in topics:
            try:
                st = snap(parse_hms(t["start"]), starts)
            except (KeyError, ValueError):
                continue
            if cs <= st < ce:
                out.append({"start": st, "title": t.get("title", ""),
                            "summary": t.get("summary", ""), "window": i})
    out.sort(key=lambda t: t["start"])
    dedup = []
    for t in out:
        if not (dedup and t["start"] == dedup[-1]["start"]):
            dedup.append(t)
    if dedup:
        dedup[0]["start"] = 0.0
    return dedup


def merge_groups(llm, ctx, items, starts, size):
    """LLM merge in groups of `size` topics so each answer fits max_tokens.

    Each group after the first is prefixed with the last already-merged entry, so a
    subject cut by a group boundary can still be merged. A rejected group keeps its
    stitched entries instead of failing the whole pass.
    Returns (final topics, [{"part", "reason"}] for rejected groups).
    """
    final, rejected = [], []
    groups = [items[i:i + size] for i in range(0, len(items), size)]
    for g, group in enumerate(groups):
        carried = final.pop() if final else None
        inp = ([carried] if carried else []) + group
        lines = "".join(f"[{hms(t['start'])}] {t['title']} — {t['summary']}\n" for t in inp)
        user = (f"{ctx}{CARRIED_NOTE if carried else ''}\nTopic intervals, part {g + 1} of "
                f"{len(groups)} ({len(inp)} entries):\n\n{lines}")
        try:
            res = llm.ask_json(f"merge_{g:03d}", MERGE_SYSTEM, user)
            merged = []
            for t in res.get("topics", []):
                s = snap(parse_hms(t["start"]), starts)
                if merged and s <= merged[-1]["start"]:
                    raise ValueError(f"non-monotonic start {t['start']}")
                merged.append({"start": s, "title": t["title"], "summary": t.get("summary", "")})
            # inp[0] may sit before the first segment (the very first topic starts at 0)
            if not merged or merged[0]["start"] != snap(inp[0]["start"], starts):
                raise ValueError("result does not start with the first input entry")
            merged[0]["start"] = inp[0]["start"]
        except (RuntimeError, ValueError, KeyError, TypeError) as e:
            log(f"merge: part {g + 1}/{len(groups)} rejected ({e}); keeping stitched entries")
            merged = inp
            rejected.append({"part": g + 1, "reason": str(e)})
        final.extend(merged)
        log(f"merge: part {g + 1}/{len(groups)}: {len(inp)} -> {len(merged)} entries")
    return final, rejected


def context_block(meta):
    desc = (meta.get("description") or "").strip()
    if len(desc) > 3000:
        desc = desc[:3000] + " ..."
    who = meta.get("uploader") or meta.get("channel") or "unknown"
    return (f"Podcast: {meta.get('title')}\nChannel: {who}\n"
            f"Description (may help with names and terms):\n{desc}\n")


def stage_topics(d, args):
    meta = read_json(d / "meta.json")
    segs = text_segments(d, args.text_head)
    total = segs[-1]["end"]
    wins = make_windows(total, args.window_minutes * 60, args.overlap_minutes * 60)
    tdir = d / "topics"
    if args.force_stage:
        shutil.rmtree(tdir, ignore_errors=True)
    tdir.mkdir(exist_ok=True)
    for f in tdir.glob("pass1_*.json"):
        if int(f.stem.split("_")[1]) >= len(wins):
            f.unlink()  # left over from a run with smaller windows
    llm = LLM(args, d / "llm")
    ctx = context_block(meta)
    log(f"topics: {len(wins)} windows of {args.window_minutes:g} min "
        f"(overlap {args.overlap_minutes:g}), concurrency {args.concurrency}")

    def run(i):
        s, e, cs, ce = wins[i]
        out = tdir / f"pass1_{i:03d}.json"
        # reuse a cached window only if it was cut with the same parameters
        if out.exists() and read_json(out)["window"] == [s, e, cs, ce]:
            return
        chunk = [x for x in segs if s <= x["start"] < e]
        topics = []
        if chunk:
            lines = "".join(f"[{hms(x['start'])}] {x['text']}\n" for x in chunk)
            user = (f"{ctx}\nFragment {i + 1} of {len(wins)}, {hms(chunk[0]['start'])} - "
                    f"{hms(chunk[-1]['end'])}:\n\n{lines}")
            topics = llm.ask_json(f"pass1_{i:03d}", PASS1_SYSTEM, user).get("topics", [])
        write_json(out, {"window": [s, e, cs, ce], "topics": topics})
        log(f"topics: window {i + 1}/{len(wins)} done, {len(topics)} topics")

    with cf.ThreadPoolExecutor(args.concurrency) as ex:
        for f in cf.as_completed([ex.submit(run, i) for i in range(len(wins))]):
            f.result()

    pass1 = [read_json(tdir / f"pass1_{i:03d}.json") for i in range(len(wins))]
    items = stitch([(p["window"], p["topics"]) for p in pass1], [x["start"] for x in segs])
    write_json(tdir / "stitched.json", {"total": total, "topics": items})
    log(f"topics: {len(items)} intervals after stitching")


def stage_merge(d, args):
    meta = read_json(d / "meta.json")
    st = read_json(d / "topics" / "stitched.json")
    total, items = st["total"], st["topics"]
    starts = [x["start"] for x in text_segments(d, args.text_head)]
    final, rejected, groups = items, [], 0
    if not args.no_merge and len(items) > 1:
        llm = LLM(args, d / "llm")
        groups = -(-len(items) // args.merge_group)
        final, rejected = merge_groups(llm, context_block(meta), items, starts, args.merge_group)
    for i, t in enumerate(final):
        t["end"] = final[i + 1]["start"] if i + 1 < len(final) else total
    write_json(d / "topics.json", {
        "merge": {"groups": groups, "rejected": rejected} if groups else None,
        "topics": [{"start": hms(t["start"]), "end": hms(t["end"]), "start_sec": t["start"],
                    "end_sec": t["end"], "title": t["title"], "summary": t["summary"]}
                   for t in final]})
    (d / "topics.md").write_text(render_markdown(meta, final, rejected, groups, args.md_lang))
    log(f"merge: {len(final)} topics, {len(rejected)} of {groups} merge parts rejected "
        f"-> topics.md")


def detect_lang(texts):
    s = " ".join(texts)
    cyr = len(re.findall(r"[а-яё]", s, flags=re.I))
    lat = len(re.findall(r"[a-z]", s, flags=re.I))
    return "ru" if cyr > lat else "en"


def time_link(meta, sec):
    url = meta.get("webpage_url") or ""
    youtube = (meta.get("extractor_key") or "").lower() == "youtube" or "youtube.com/" in url
    if youtube and meta.get("id"):
        return f"https://youtu.be/{meta['id']}?t={int(sec)}"
    return None


def render_markdown(meta, topics, rejected, groups, lang="auto"):
    if lang == "auto":
        lang = detect_lang([t["title"] for t in topics])
    lb = LABELS[lang]
    head = [x for x in (meta.get("webpage_url") or meta.get("local_path"),
                        meta.get("uploader"), hms(meta.get("duration") or 0)) if x]
    out = [f"# {meta.get('title')}", "", " · ".join(head), "",
           f"{lb['topics']}: {len(topics)}"]
    if rejected:
        out[-1] += f" ({lb['kept'].format(n=len(rejected), m=groups)})"
    out.append("")
    for t in topics:
        span = f"{hms(t['start'])}–{hms(t['end'])}"
        link = time_link(meta, t["start"])
        out.append(f"- {f'[{span}]({link})' if link else span} **{t['title']}**  ")
        out.append(f"  {t['summary']}")
    if meta.get("chapters"):
        out += ["", f"## {lb['chapters']}", ""]
        out += [f"- {hms(c['start_time'])} {c['title']}" for c in meta["chapters"]]
    return "\n".join(out) + "\n"
