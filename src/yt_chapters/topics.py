"""Topic stages: per-window LLM segmentation, stitching, merge and outline passes, markdown."""
import bisect
import concurrent.futures as cf
import hashlib
import json
import re
import shutil

from .check import find_quote, foreign_words, transcript_words
from .llm import LLM, context_window
from .util import hms, log, parse_hms, read_json, write_json

KINDS = ("content", "ad", "donations", "greeting", "technical")
# the merge prompt shows kinds as "(ad)"; models sometimes copy that into the title
KIND_TAG = re.compile(r"^\s*\((?:" + "|".join(KINDS) + r")\)\s*")

PASS1_SYSTEM = """You segment podcast transcripts into topics.
You get a fragment of an automatic speech-recognition transcript; each line starts with
its timestamp [HH:MM:SS]. Recognition errors are possible; infer meaning from context.

Split the fragment into consecutive thematic intervals: a new interval starts where the
conversation moves to a different subject. Typical interval is 3-15 minutes; do not create
intervals shorter than ~2 minutes unless the subject clearly changes. Intervals must cover
the fragment from its first to its last line without gaps or overlaps, and each "start"
must be a timestamp copied from a transcript line.

For every interval give:
- "title": up to ~10 words;
- "summary": 1-2 sentences: what was said, key claims, names;
- "quote": 5-12 consecutive words copied exactly, character for character, from one
  transcript line near the start of the interval that shows what it is about;
- "kind": "content" for the actual conversation, or "ad" (sponsor or self-promotion),
  "donations" (reading donations and thanking donors), "greeting" (hellos, goodbyes,
  small talk about the stream itself), "technical" (sound or connection problems, pauses).
Write title and summary in the language of the transcript only: do not insert words of
another language unless they were spoken.

Reply with JSON only:
{"topics": [{"start": "HH:MM:SS", "end": "HH:MM:SS", "title": "...", "summary": "...",
  "quote": "...", "kind": "content"}]}"""

# --whole: the same task over the whole transcript in one request
WHOLE_SYSTEM = (PASS1_SYSTEM
                .replace("You get a fragment of an automatic", "You get the whole automatic")
                .replace("Split the fragment into", "Split the transcript into")
                .replace("cover\nthe fragment from", "cover\nthe transcript from"))
assert WHOLE_SYSTEM.count("fragment") == 0, "PASS1_SYSTEM wording changed"
WHOLE_MAX_TOKENS = 65536
CHARS_PER_TOKEN = 3  # rough, on the safe side for Russian and English

MERGE_SYSTEM = """You edit a table of contents of a long podcast.
You get topic intervals produced independently for consecutive fragments of the
transcript. Neighbouring entries may describe the same subject because a fragment
boundary cut through it.

Produce the final table of contents:
- merge neighbouring entries that are about the same subject (take the earliest start,
  write a combined title and summary);
- keep entries that are genuinely different subjects separate; do not merge just to
  shorten the list; never merge entries of different kinds (shown in brackets);
- keep the original start timestamps (copy them exactly), keep chronological order;
- the kind in brackets is only a hint: never put it into titles;
- make titles consistent in style, concise and specific (avoid generic ones like
  "Discussion" or "Continuation").
Write in the language of the input only.

Reply with JSON only:
{"topics": [{"start": "HH:MM:SS", "title": "...", "summary": "..."}]}"""

CARRIED_NOTE = """
The first entry is the end of the already-edited previous part: keep its start, output
it first, merge following entries into it only if they continue the same subject.
"""

OUTLINE_SYSTEM = """You make a short outline of a long podcast for its viewers.
You get its detailed table of contents: start timestamps and topic titles.

Group consecutive entries into about {n} large parts (no fewer than {lo}, no more than
{hi}) so that a newcomer sees the structure of the whole stream at a glance. Each part
starts at the start timestamp of one of the entries (copy it exactly); the first part
starts at the first entry. Give each part a short title (up to 6 words) in the language
of the input, specific to its content.

Reply with JSON only:
{{"parts": [{{"start": "HH:MM:SS", "title": "..."}}]}}"""

LABELS = {
    "en": {"topics": "Topics", "parts": "parts", "chapters": "Author's chapters",
           "youtube": "Chapters for the YouTube description", "details": "Topics in detail",
           "kept": "{n} of {m} merge parts were rejected and are shown as stitched",
           "unverified": "{n} without a confirming quote",
           "no_quote": "quote not found in the transcript",
           "foreign": "words not in the transcript",
           "hidden": "{n} hidden (ads, donations, greetings, technical)",
           "ad": "ad", "donations": "donations", "greeting": "greetings",
           "technical": "technical", "text": "Full text",
           "unedited": "text pieces left as transcribed: {n}"},
    "ru": {"topics": "Темы", "parts": "частей", "chapters": "Главы автора",
           "youtube": "Главы для описания на YouTube", "details": "Подробно",
           "kept": "{n} из {m} частей сводки отклонены, показаны без сводки",
           "unverified": "{n} без подтверждающей цитаты",
           "no_quote": "цитата не найдена в расшифровке", "foreign": "слова не из расшифровки",
           "hidden": "{n} скрыто (реклама, донаты, приветствия, технические)",
           "ad": "реклама", "donations": "донаты", "greeting": "приветствия",
           "technical": "техническое", "text": "Текст",
           "unedited": "кусков текста без правки: {n}"},
}


def llm_mode(args):
    """Fingerprint parts for LLM settings that change answers; empty for the defaults,
    so caches made before a setting existed stay valid."""
    return ["no-thinking"] if args.llm_no_thinking else []


def fingerprint(*parts):
    h = hashlib.sha256()
    for p in parts:
        h.update(json.dumps(p, ensure_ascii=False, sort_keys=True).encode())
        h.update(b"\0")
    return h.hexdigest()[:16]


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


def annotate(topics, chunk):
    """Check each topic's quote against the window's transcript; normalize its kind."""
    for t in topics:
        seg = find_quote(t.get("quote"), chunk)
        t["quote_at"] = seg["start"] if seg else None
        if t.get("kind") not in KINDS:
            t["kind"] = "content"
    return topics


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
                            "summary": t.get("summary", ""), "quote": t.get("quote", ""),
                            "quote_at": t.get("quote_at"), "kind": t.get("kind", "content"),
                            "window": i})
    out.sort(key=lambda t: t["start"])
    dedup = []
    for t in out:
        if not (dedup and t["start"] == dedup[-1]["start"]):
            dedup.append(t)
    if dedup:
        dedup[0]["start"] = 0.0
    return dedup


def entry_line(t):
    kind = "" if (t.get("kind") or "content") == "content" else f" ({t['kind']})"
    return f"[{hms(t['start'])}]{kind} {t['title']} — {t['summary']}\n"


def attach(merged, stitched):
    """Give merged entries the quote/kind of the stitched entry they start with.

    The merge pass only rewrites titles and summaries; a start that matches no stitched
    entry takes the attributes of the closest earlier one.
    """
    starts = [t["start"] for t in stitched]
    for t in merged:
        src = stitched[max(0, bisect.bisect_right(starts, t["start"]) - 1)]
        t["quote"], t["quote_at"] = src.get("quote"), src.get("quote_at")
        t["kind"] = src.get("kind") or "content"
    return merged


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
        lines = "".join(entry_line(t) for t in inp)
        user = (f"{ctx}{CARRIED_NOTE if carried else ''}\nTopic intervals, part {g + 1} of "
                f"{len(groups)} ({len(inp)} entries):\n\n{lines}")
        log(f"merge: part {g + 1}/{len(groups)}: {len(inp)} entries sent, waiting for the LLM")
        try:
            res = llm.ask_json(f"merge_{g:03d}", MERGE_SYSTEM, user)
            merged = []
            for t in res.get("topics", []):
                s = snap(parse_hms(t["start"]), starts)
                if merged and s <= merged[-1]["start"]:
                    raise ValueError(f"non-monotonic start {t['start']}")
                merged.append({"start": s, "title": KIND_TAG.sub("", t["title"]),
                               "summary": t.get("summary", "")})
            # inp[0] may sit before the first segment (the very first topic starts at 0)
            if not merged or merged[0]["start"] != snap(inp[0]["start"], starts):
                raise ValueError("result does not start with the first input entry")
            merged[0]["start"] = inp[0]["start"]
            attach(merged, inp)
        except (RuntimeError, ValueError, KeyError, TypeError) as e:
            log(f"merge: part {g + 1}/{len(groups)} rejected ({e}); keeping stitched entries")
            merged = inp
            rejected.append({"part": g + 1, "reason": str(e)})
        final.extend(merged)
        log(f"merge: part {g + 1}/{len(groups)}: {len(inp)} -> {len(merged)} entries")
    return final, rejected


def outline_size(duration):
    """How many top-level parts to ask for: about two per hour, 3..15."""
    n = max(3, min(15, round(duration / 1800)))
    return n, max(3, n - 3), min(20, n + 3)


def make_outline(llm, ctx, topics, duration):
    """Group topics into a few large parts; returns [{"start", "title"}] or None.

    Every part must start exactly at a topic start, in order, the first at the first
    topic; anything else rejects the outline (the file is then written without it).
    """
    if len(topics) < 6:
        return None
    n, lo, hi = outline_size(duration)
    lines = "".join(f"[{hms(t['start'])}] {t['title']}\n" for t in topics)
    log(f"outline: {len(topics)} topics sent, asking for {n} large parts")
    try:
        res = llm.ask_json("outline", OUTLINE_SYSTEM.format(n=n, lo=lo, hi=hi),
                           f"{ctx}\nTable of contents ({len(topics)} entries):\n\n{lines}")
        by_time = {hms(t["start"]): t["start"] for t in topics}
        parts = []
        for p in res.get("parts", []):
            ts = hms(parse_hms(p["start"]))
            if ts not in by_time:
                raise ValueError(f"part start {p['start']} is not a topic start")
            if parts and by_time[ts] <= parts[-1]["start"]:
                raise ValueError(f"non-monotonic start {p['start']}")
            parts.append({"start": by_time[ts], "title": p["title"]})
        if len(parts) < 3:
            raise ValueError(f"only {len(parts)} parts")
        if parts[0]["start"] != topics[0]["start"]:
            raise ValueError("first part does not start at the first topic")
        return parts
    except (RuntimeError, ValueError, KeyError, TypeError) as e:
        log(f"outline: rejected ({e}); writing topics without the outline")
        return None


def context_block(meta):
    desc = (meta.get("description") or "").strip()
    if len(desc) > 3000:
        desc = desc[:3000] + " ..."
    who = meta.get("uploader") or meta.get("channel") or "unknown"
    return (f"Podcast: {meta.get('title')}\nChannel: {who}\n"
            f"Description (may help with names and terms):\n{desc}\n")


def whole_topics(d, args, meta, segs, total):
    """--whole: the full transcript in one request. Returns False if it does not fit the
    context the server reports (the caller then cuts it into windows as usual)."""
    tdir = d / "topics"
    lines = "".join(f"[{hms(x['start'])}] {x['text']}\n" for x in segs)
    user = f"{context_block(meta)}\nWhole transcript, 00:00:00 - {hms(total)}:\n\n{lines}"
    need = (len(WHOLE_SYSTEM) + len(user)) // CHARS_PER_TOKEN
    ctx_size = context_window(args.llm_base_url, args.llm_api_key, args.llm_model)
    max_tokens = WHOLE_MAX_TOKENS
    if ctx_size:
        max_tokens = min(max_tokens, ctx_size - need)
        if max_tokens < 16384:
            log(f"topics: --whole needs ~{need:,} tokens of input, {args.llm_model} has "
                f"{ctx_size:,} context; cutting into windows instead")
            return False
    log(f"topics: whole transcript in one request, ~{need:,} input tokens, context "
        f"{f'{ctx_size:,}' if ctx_size else 'unknown'}, answer up to {max_tokens:,}")
    out = tdir / "whole.json"
    key = fingerprint(args.llm_model, WHOLE_SYSTEM, user, *llm_mode(args))
    if out.exists() and read_json(out).get("key") == key:
        log("topics: reused from cache")
    else:
        llm = LLM(args, d / "llm")
        topics = llm.ask_json("whole", WHOLE_SYSTEM, user, max_tokens=max_tokens
                              ).get("topics", [])
        annotate(topics, segs)
        write_json(out, {"key": key, "topics": topics})
        log(f"topics: {len(topics)} topics")
    topics = read_json(out)["topics"]
    items = stitch([((0, total, 0, total), topics)], [x["start"] for x in segs])
    write_json(tdir / "stitched.json", {"total": total, "topics": items, "whole": True})
    return True


def stage_topics(d, args):
    """Per-window segmentation. Windows are cached by a fingerprint of everything that
    shapes the answer (model, prompt, context, transcript text), so changing any of them
    recomputes exactly the windows affected."""
    meta = read_json(d / "meta.json")
    segs = text_segments(d, args.text_head)
    total = segs[-1]["end"]
    wins = make_windows(total, args.window_minutes * 60, args.overlap_minutes * 60)
    tdir = d / "topics"
    if args.force_stage:
        shutil.rmtree(tdir, ignore_errors=True)
    tdir.mkdir(exist_ok=True)
    if getattr(args, "whole", False) and whole_topics(d, args, meta, segs, total):
        return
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
        chunk = [x for x in segs if s <= x["start"] < e]
        lines = "".join(f"[{hms(x['start'])}] {x['text']}\n" for x in chunk)
        user = (f"{ctx}\nFragment {i + 1} of {len(wins)}, {hms(s)} - {hms(e)}:\n\n{lines}")
        key = fingerprint(args.llm_model, PASS1_SYSTEM, user, [s, e, cs, ce],
                          *llm_mode(args))
        if out.exists() and read_json(out).get("key") == key:
            return False
        topics = []
        if chunk:
            topics = llm.ask_json(f"pass1_{i:03d}", PASS1_SYSTEM, user).get("topics", [])
            annotate(topics, chunk)
        write_json(out, {"window": [s, e, cs, ce], "key": key, "topics": topics})
        log(f"topics: window {i + 1}/{len(wins)} done, {len(topics)} topics")
        return True

    with cf.ThreadPoolExecutor(args.concurrency) as ex:
        fresh = sum(f.result() for f in [ex.submit(run, i) for i in range(len(wins))])
    if fresh < len(wins):
        log(f"topics: {len(wins) - fresh} windows reused from cache")

    pass1 = [read_json(tdir / f"pass1_{i:03d}.json") for i in range(len(wins))]
    items = stitch([(p["window"], p["topics"]) for p in pass1], [x["start"] for x in segs])
    write_json(tdir / "stitched.json", {"total": total, "topics": items})
    log(f"topics: {len(items)} intervals after stitching")


def stage_merge(d, args):
    """Merge and outline passes (cached by fingerprint), then topics.json and topics.md."""
    meta = read_json(d / "meta.json")
    st = read_json(d / "topics" / "stitched.json")
    total, items = st["total"], st["topics"]
    no_merge = args.no_merge or st.get("whole", False)  # one answer: no boundaries to fix
    segs = text_segments(d, args.text_head)
    starts = [x["start"] for x in segs]
    cache = d / "topics" / "merged.json"
    key = fingerprint(args.llm_model, MERGE_SYSTEM, OUTLINE_SYSTEM, items, args.merge_group,
                      no_merge, args.no_outline, context_block(meta),
                      *llm_mode(args))
    if cache.exists() and not args.force_stage and read_json(cache).get("key") == key:
        res = read_json(cache)
        log("merge: reused from cache")
    else:
        final, rejected, groups, outline = items, [], 0, None
        llm = None
        if not no_merge and len(items) > 1:
            llm = LLM(args, d / "llm")
            groups = -(-len(items) // args.merge_group)
            final, rejected = merge_groups(llm, context_block(meta), items, starts,
                                           args.merge_group)
        if not args.no_outline:
            llm = llm or LLM(args, d / "llm")
            outline = make_outline(llm, context_block(meta), final, total)
        res = {"key": key, "topics": final, "rejected": rejected, "groups": groups,
               "outline": outline}
        write_json(cache, res)

    unverified = sum(t.get("quote_at") is None for t in res["topics"])
    log(f"merge: {len(res['topics'])} topics, {len(res['outline'] or [])} outline parts, "
        f"{len(res['rejected'])} of {res['groups']} merge parts rejected, "
        f"{unverified} unverified")
    write_outputs(d, args)


def final_topics(d, args):
    """Merged topics with end times and foreign-word checks, plus the merge results."""
    res = read_json(d / "topics" / "merged.json")
    total = read_json(d / "topics" / "stitched.json")["total"]
    segs = text_segments(d, args.text_head)
    final = res["topics"]
    vocabulary = transcript_words(segs)
    russian = detect_lang([s["text"] for s in segs[:200]]) == "ru"
    for i, t in enumerate(final):
        t["end"] = final[i + 1]["start"] if i + 1 < len(final) else total
        t["foreign"] = (foreign_words(f"{t['title']} {t['summary']}", vocabulary)
                        if russian else [])
    return final, res


def write_outputs(d, args, texts=None, unedited=0):
    """topics.json and topics.md; `texts` ({topic index: edited text}) adds the full text."""
    meta = read_json(d / "meta.json")
    final, res = final_topics(d, args)
    for i, t in enumerate(final):
        t["text"] = (texts or {}).get(i)
    write_json(d / "topics.json", {
        "merge": {"groups": res["groups"], "rejected": res["rejected"]} if res["groups"] else None,
        "outline": [{"start": hms(p["start"]), "start_sec": p["start"], "title": p["title"]}
                    for p in res["outline"] or []],
        "topics": [{"start": hms(t["start"]), "end": hms(t["end"]), "start_sec": t["start"],
                    "end_sec": t["end"], "kind": t.get("kind", "content"), "title": t["title"],
                    "summary": t["summary"], "quote": t.get("quote"),
                    "quote_at": t.get("quote_at"), "foreign_words": t["foreign"],
                    **({"text": t["text"]} if texts else {})}
                   for t in final]})
    (d / "topics.md").write_text(render_markdown(
        meta, final, res["outline"], res["rejected"], res["groups"], args.md_lang,
        args.hide_filler, unedited))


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


def yt_time(sec, long):
    """Timestamp as YouTube writes it in descriptions: M:SS, or H:MM:SS for long videos."""
    sec = int(sec)
    if long:
        return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"
    return f"{sec // 60}:{sec % 60:02d}"


def youtube_chapters(entries, duration):
    """Lines for the YouTube description, or [] if they would break its chapter rules:
    first at 0:00, at least three, each at least 10 seconds long."""
    if len(entries) < 3:
        return []
    bounds = [e["start"] for e in entries] + [duration]
    if any(b - a < 10 for a, b in zip(bounds, bounds[1:], strict=False)):
        return []
    long = duration >= 3600
    return [f"{yt_time(0 if i == 0 else e['start'], long)} {e['title']}"
            for i, e in enumerate(entries)]


def part_heading(meta, p, level):
    link = time_link(meta, p["start"])
    ts = f"[{hms(p['start'])}]({link})" if link else hms(p["start"])
    return f"{'#' * level} {ts} {p['title']}"


def render_markdown(meta, topics, outline, rejected, groups, lang="auto", hide_filler=False,
                    unedited=0):
    if lang == "auto":
        lang = detect_lang([t["title"] for t in topics])
    lb = LABELS[lang]
    duration = topics[-1]["end"] if topics else (meta.get("duration") or 0)
    head = [x for x in (meta.get("webpage_url") or meta.get("local_path"),
                        meta.get("uploader"), hms(meta.get("duration") or 0)) if x]
    stats = [f"{lb['topics']}: {len(topics)}"]
    if outline:
        stats.append(f"{lb['parts']}: {len(outline)}")
    unverified = sum(t.get("quote_at") is None for t in topics)
    if unverified:
        stats.append(lb["unverified"].format(n=unverified))
    if rejected:
        stats.append(lb["kept"].format(n=len(rejected), m=groups))
    shown = [t for t in topics if not (hide_filler and t.get("kind", "content") != "content")]
    if len(shown) < len(topics):
        stats.append(lb["hidden"].format(n=len(topics) - len(shown)))
    if unedited:
        stats.append(lb["unedited"].format(n=unedited))
    out = [f"# {meta.get('title')}", "", " · ".join(head), "", " · ".join(stats), ""]

    chapters = youtube_chapters(outline or [], duration) or (
        youtube_chapters(topics, duration) if len(topics) <= 30 else [])
    if chapters:
        out += [f"## {lb['youtube']}", "", "```", *chapters, "```", ""]

    out += [f"## {lb['details']}", ""]
    parts = outline or []
    next_part = 0
    for t in shown:
        while next_part < len(parts) and parts[next_part]["start"] <= t["start"]:
            out += ["", part_heading(meta, parts[next_part], 3), ""]
            next_part += 1
        span = f"{hms(t['start'])}–{hms(t['end'])}"
        link = time_link(meta, t["start"])
        kind = t.get("kind", "content")
        tag = f" · _{lb[kind]}_" if kind != "content" else ""
        out.append(f"- {f'[{span}]({link})' if link else span} **{t['title']}**{tag}  ")
        out.append(f"  {t['summary']}")
        if t.get("quote_at") is None:
            quote = f": «{t['quote']}»" if t.get("quote") else ""
            out.append(f"  ⚠ {lb['no_quote']}{quote}")
        if t.get("foreign"):
            out.append(f"  ⚠ {lb['foreign']}: {', '.join(t['foreign'])}")
    if meta.get("chapters"):
        out += ["", f"## {lb['chapters']}", ""]
        out += [f"- {hms(c['start_time'])} {c['title']}" for c in meta["chapters"]]
    if any(t.get("text") for t in shown):
        out += ["", f"## {lb['text']}"]
        next_part = 0
        for t in shown:
            while next_part < len(parts) and parts[next_part]["start"] <= t["start"]:
                out += ["", part_heading(meta, parts[next_part], 3)]
                next_part += 1
            out += ["", part_heading(meta, t, 4), "", t.get("text") or ""]
    return "\n".join(out) + "\n"
