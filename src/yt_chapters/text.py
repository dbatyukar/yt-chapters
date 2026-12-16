"""Edited full text: every topic's transcript rewritten as a readable interview record."""
import concurrent.futures as cf
import difflib
import re
import threading

from .llm import LLM
from .topics import (
    context_block,
    final_topics,
    fingerprint,
    llm_mode,
    text_segments,
    write_outputs,
)
from .util import hms, log, read_json, write_json

TEXT_SYSTEM = """You are a literary editor. You get an automatic speech-recognition
transcript of a fragment of a podcast or stream: spoken language with all its debris and
recognition errors. Rewrite it as the record of an interview that a magazine prints:
coherent written text in the first person, in the speaker's own voice and vocabulary,
with the same content.

Spoken language always shrinks when written down. Remove without regret:
- filler words and empty connectives ("well", "like", "you know", "so", "I mean";
  in Russian: ну, вот, короче, как бы, типа, в общем, значит, слушай, понимаешь,
  да and так as connectives, блин/блять used as a comma);
- repetitions: a word or phrase said twice is written once;
- false starts and self-interruptions;
- remarks to the equipment or to oneself that mean nothing to a reader ("ok, now",
  "where is it").
Keep swearing that carries an emotion or judgement: it is the author's voice.
Do not remove what is said on the subject, even a digression: text read aloud,
mentions of people and plans, answers to the chat.

Restructure: assemble a broken thought into one or two clear sentences, change word
order, punctuate, turn colloquial forms into written ones. Fix recognition errors where
the context makes the meaning clear.

Layout: paragraphs of 2-6 sentences and no longer than 600 characters; a new paragraph
for a new thought. A solid wall of text is a mistake. Questions from the chat, donations
read aloud and lines of other people start on a new line with a dash "— ". Write the
speaker's name ("Anna:") only if it follows unambiguously from the text.

Never: add anything that was not said (facts, conclusions, descriptions, emotions),
retell in the third person, drop thoughts, facts, examples, names or jokes. Write in
the language of the transcript. Output only the text: no headings, no comments.

A well-made record is usually 10-40% shorter than the transcript.

Example (Russian).
Transcript: Ну вот я, короче, я вчера, значит, пошёл, ну, в магазин этот, как его, ну
который на углу, и там, блять, короче, цены, ну цены такие, что я просто охуел, как
бы. Да. Вот. И я думаю, ну, а чё, ну, может, это я один такой, а может, нет.
Record: Вчера пошёл в магазин на углу, а там такие цены, что я просто охуел. И думаю:
может, это я один такой, а может, и нет.

Example 2 (Russian).
Transcript: Так, о, Виталик пишет, спасибо, Виталик, пишет: а ты будешь, ну, ролик
про, про выборы делать? Буду, буду, ну, короче, буду, но не щас, после, после нового
года где-то, да.
Record:
— Виталик спрашивает: «А ты будешь делать ролик про выборы?» Спасибо, Виталик. Буду,
но не сейчас, где-то после Нового года."""

PIECE_SECONDS = 8 * 60      # longer topics are edited in pieces of about this length
MIN_SIMILARITY = 0.35       # word-sequence similarity of the edit to the transcript
MIN_RATIO, MAX_RATIO = 0.45, 1.05
MAX_PARAGRAPH = 1200


def pieces(segs, start, end, size=PIECE_SECONDS):
    """Transcript of [start, end) as a list of texts, each about `size` seconds long."""
    chunk = [s for s in segs if start <= s["start"] < end]
    if not chunk:
        return []
    n = max(1, round((end - start) / size))
    step = (end - start) / n
    out = [[] for _ in range(n)]
    for s in chunk:
        out[min(n - 1, int((s["start"] - start) // step))].append(s["text"])
    return [" ".join(p) for p in out if p]


def check_edit(raw, text):
    """The edited text, cleaned up; ValueError if it is not an edit of `raw`.

    Catches what models actually do instead: return the transcript unchanged as one
    block, summarize it, answer with a question, loop, or write about something else.
    """
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    if not text:
        raise ValueError("empty answer")
    ratio = len(text) / max(1, len(raw))
    if not MIN_RATIO <= ratio <= MAX_RATIO:
        raise ValueError(f"length {ratio:.0%} of the transcript")
    sim = difflib.SequenceMatcher(None, raw.lower().split(), text.lower().split(),
                                  autojunk=False).ratio()
    if sim < MIN_SIMILARITY:
        raise ValueError(f"similarity to the transcript {sim:.2f}")
    longest = max(len(p) for p in text.split("\n\n"))
    if longest > MAX_PARAGRAPH and len(raw) > MAX_PARAGRAPH:
        raise ValueError(f"paragraph of {longest} characters")
    return text


def fallback(raw):
    """The transcript itself, cut into paragraphs, for a piece the model failed on."""
    sentences = re.split(r"(?<=[.!?…])\s+", raw)
    paras, cur = [], ""
    for s in sentences:
        if cur and len(cur) + len(s) > 500:
            paras.append(cur)
            cur = ""
        cur = f"{cur} {s}".strip()
    return "\n\n".join(paras + [cur] if cur else paras)


def stage_text(d, args):
    """Edit every topic's transcript (cached per piece by fingerprint), then rewrite
    topics.json and topics.md with the text. Skipped unless --text is given."""
    if not args.text:
        return
    meta = read_json(d / "meta.json")
    segs = text_segments(d, args.text_head)
    topics, _ = final_topics(d, args)
    tdir = d / "text"
    tdir.mkdir(exist_ok=True)
    llm = LLM(args, d / "llm")
    ctx = context_block(meta)
    jobs = [(i, k, raw) for i, t in enumerate(topics)
            if not (args.hide_filler and t.get("kind", "content") != "content")
            for k, raw in enumerate(pieces(segs, t["start"], t["end"]))]
    log(f"text: {len(jobs)} pieces in {len(topics)} topics")
    texts, todo = {}, []
    for i, k, raw in jobs:
        t = topics[i]
        user = (f"{ctx}\nTopic: {t['title']} — {t['summary']}\n\n"
                f"Transcript fragment:\n\n{raw}")
        key = fingerprint(args.llm_model, TEXT_SYSTEM, user, *llm_mode(args))
        out = tdir / f"{i:03d}_{k:02d}.json"
        cached = read_json(out) if out.exists() else None
        if not (cached and cached.get("key") == key):
            todo.append((i, k, raw, user, key, out))
    lock, done = threading.Lock(), [0]

    def run(job):
        i, k, raw, user, key, out = job
        t = topics[i]
        try:
            text, ok = llm.ask(f"text_{i:03d}_{k:02d}", TEXT_SYSTEM, user,
                               lambda a: check_edit(raw, a), attempts=4), True
        except RuntimeError as e:
            log(f"text: {hms(t['start'])} piece {k + 1}: kept unedited ({e})")
            text, ok = fallback(raw), False
        write_json(out, {"key": key, "text": text, "edited": ok})
        with lock:
            done[0] += 1
            n = done[0]
        log(f"text: {n}/{len(todo)} done ({hms(t['start'])} {t['title'][:40]})")

    if todo:
        log(f"text: {len(todo)} pieces to edit, concurrency {args.concurrency}")
    with cf.ThreadPoolExecutor(args.concurrency) as ex:
        for f in [ex.submit(run, job) for job in todo]:
            f.result()
    failed = 0
    for i, k, _ in jobs:
        cached = read_json(tdir / f"{i:03d}_{k:02d}.json")
        failed += not cached["edited"]
        texts.setdefault(i, []).append(cached["text"])
    fresh = len(todo)
    if fresh < len(jobs):
        log(f"text: {len(jobs) - fresh} pieces reused from cache")
    write_outputs(d, args, {i: "\n\n".join(p) for i, p in texts.items()}, failed)
    log(f"text: {len(jobs) - failed} of {len(jobs)} pieces edited, "
        f"{failed} kept as transcribed -> topics.md")
