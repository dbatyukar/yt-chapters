import re

import pytest

from yt_chapters.topics import (
    detect_lang,
    make_outline,
    make_windows,
    merge_groups,
    outline_size,
    render_markdown,
    snap,
    stitch,
    youtube_chapters,
)
from yt_chapters.util import hms


@pytest.mark.parametrize("total,window,overlap", [
    (900, 1200, 180),      # shorter than one window
    (1200, 1200, 180),     # exactly one window
    (31526, 1200, 180),    # 8h45m podcast
    (900, 360, 120),
    (1020, 360, 120),      # ends exactly on a step boundary
])
def test_windows_cores_tile_the_audio(total, window, overlap):
    wins = make_windows(total, window, overlap)
    assert wins[0][2] == 0 and wins[-1][3] == total
    for (s, e, cs, ce), nxt in zip(wins, wins[1:] + [None], strict=True):
        assert 0 <= s <= cs < ce <= e <= total
        assert e - s <= window
        if nxt:
            assert ce == nxt[2]          # cores are contiguous
            assert nxt[0] < e            # windows overlap
    assert wins[-1][1] == total


def test_windows_reject_bad_overlap():
    with pytest.raises(ValueError):
        make_windows(1000, 60, 60)


def test_snap():
    starts = [9.8, 20.0, 35.5]
    assert snap(0, starts) == 9.8
    assert snap(27, starts) == 20.0
    assert snap(28, starts) == 35.5
    assert snap(1e6, starts) == 35.5


def topic(sec, title="t", summary="s"):
    return {"start": hms(sec), "title": title, "summary": summary}


def test_stitch_takes_each_topic_from_the_window_that_owns_it():
    starts = [float(x) for x in range(0, 900, 10)]
    wins = make_windows(900, 360, 120)          # cores: 0-300, 300-540, 540-780, 780-900
    per_window = [
        [topic(0, "intro"), topic(200, "A"), topic(320, "B (seen from w0)")],
        [topic(240, "A again"), topic(320, "B"), topic(500, "C")],
        [topic(480, "B tail"), topic(560, "D")],
        [topic(720, "D again"), topic(800, "E")],
    ]
    out = stitch(list(zip(wins, per_window, strict=True)), starts)
    assert [t["title"] for t in out] == ["intro", "A", "B", "C", "D", "E"]
    assert out[0]["start"] == 0.0


def test_stitch_first_topic_starts_at_zero_and_skips_garbage():
    starts = [9.8, 50.0, 120.0]
    wins = make_windows(200, 1200, 180)
    out = stitch([(wins[0], [topic(10, "x"), {"title": "no start"},
                             {"start": "bad", "title": "y"}, topic(120, "z")])], starts)
    assert [(t["start"], t["title"]) for t in out] == [(0.0, "x"), (120.0, "z")]


class FakeLLM:
    """Answers merge requests with a function of the input entries."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def ask_json(self, name, system, user, attempts=5):
        entries = [line for line in user.splitlines() if line.startswith("[")]
        self.calls.append(entries)
        return self.answer(len(self.calls) - 1, entries)


def echo(_, entries):
    """Merge answer that keeps every entry: start, title without the kind tag."""
    return {"topics": [{"start": e[1:9], "title": re.sub(r"^\(\w+\) ", "", e[11:]).split(" — ")[0],
                        "summary": "m"} for e in entries]}


def items(n, step=100, first=0.0):
    return [{"start": first if i == 0 else i * step + 9.8, "title": f"T{i}", "summary": "s"}
            for i in range(n)]


STARTS = [9.8] + [i * 100 + 9.8 for i in range(1, 100)]


def test_merge_first_group_accepted_although_first_segment_is_not_at_zero():
    # regression: stitched topic 0 starts at 0.0, the LLM echoes 00:00:00, which snaps
    # to the first segment (9.8s); the group used to be rejected for that
    final, rejected = merge_groups(FakeLLM(echo), "", items(5), STARTS, 30)
    assert rejected == []
    assert final[0]["start"] == 0.0 and len(final) == 5


def test_merge_carries_last_entry_into_next_group():
    llm = FakeLLM(echo)
    final, rejected = merge_groups(llm, "", items(7), STARTS, 3)
    assert rejected == []
    assert len(llm.calls) == 3
    assert llm.calls[1][0].endswith("T2 — m")        # carried, already merged entry
    assert [t["title"] for t in final] == [f"T{i}" for i in range(7)]


def test_merge_can_join_carried_entry_with_next_group():
    def join_first_two(call, entries):
        res = echo(call, entries)
        if call == 1:
            del res["topics"][1]
        return res
    final, _ = merge_groups(FakeLLM(join_first_two), "", items(6), STARTS, 3)
    assert [t["title"] for t in final] == ["T0", "T1", "T2", "T4", "T5"]


@pytest.mark.parametrize("bad", [
    lambda c, e: {"topics": []},
    lambda c, e: {"topics": list(reversed(echo(c, e)["topics"]))},
    lambda c, e: {"topics": [{"start": "00:00:00"}]},
    lambda c, e: (_ for _ in ()).throw(RuntimeError("gave up")),
])
def test_merge_rejected_group_keeps_stitched_entries(bad):
    def answer(call, entries):
        return bad(call, entries) if call == 1 else echo(call, entries)
    final, rejected = merge_groups(FakeLLM(answer), "", items(6), STARTS, 3)
    assert [r["part"] for r in rejected] == [2]
    assert [t["title"] for t in final] == [f"T{i}" for i in range(6)]
    starts = [t["start"] for t in final]
    assert starts == sorted(starts)


META = {"id": "abc", "title": "Эфир", "extractor_key": "Youtube", "duration": 700,
        "webpage_url": "https://www.youtube.com/watch?v=abc", "uploader": "Канал",
        "chapters": [{"start_time": 0, "title": "Начало"}]}


def test_markdown_links_and_language():
    topics = [{"start": 0.0, "end": 300.0, "title": "Приветствие", "summary": "...",
               "quote_at": 1.0},
              {"start": 300.0, "end": 700.0, "title": "Новости", "summary": "...",
               "quote_at": 301.0}]
    md = render_markdown(META, topics, None, [{"part": 2, "reason": "x"}], 3)
    assert "[00:05:00–00:11:40](https://youtu.be/abc?t=300)" in md
    assert "Темы: 2 · 1 из 3" in md and "## Главы автора" in md
    assert "⚠" not in md and "```" not in md      # two topics: too few for YouTube chapters
    local = dict(META, extractor_key=None, webpage_url=None, local_path="/x.mp3")
    md = render_markdown(local, topics, None, [], 1, "en")
    assert "- 00:00:00–00:05:00 **Приветствие**" in md and "Topics: 2" in md


def long_topics():
    kinds = ["greeting", "content", "ad", "content", "content", "content", "donations",
             "content"]
    return [{"start": i * 600.0, "end": (i + 1) * 600.0, "title": f"Тема {i}",
             "summary": "о чём-то", "kind": k, "quote": "цитата", "quote_at": i * 600.0 + 5,
             "foreign": []} for i, k in enumerate(kinds)]


def test_markdown_outline_youtube_block_and_markers():
    topics = long_topics()
    topics[3]["quote_at"] = None
    topics[4]["foreign"] = ["announcing"]
    outline = [{"start": 0.0, "title": "Начало"}, {"start": 1800.0, "title": "Середина"},
               {"start": 3600.0, "title": "Конец"}]
    md = render_markdown(META, topics, outline, [], 2)
    assert "```\n0:00:00 Начало\n0:30:00 Середина\n1:00:00 Конец\n```" in md
    assert "### [00:30:00](https://youtu.be/abc?t=1800) Середина" in md
    assert md.index("### [00:30:00]") < md.index("**Тема 3**") < md.index("### [01:00:00]")
    assert "**Тема 2** · _реклама_" in md
    assert "⚠ цитата не найдена в расшифровке: «цитата»" in md
    assert "⚠ слова не из расшифровки: announcing" in md
    assert "частей: 3" in md and "1 без подтверждающей цитаты" in md
    hidden = render_markdown(META, topics, outline, [], 2, hide_filler=True)
    assert "Тема 2" not in hidden and "Тема 0" not in hidden and "3 скрыто" in hidden


def test_youtube_chapters_rules():
    entries = [{"start": 0.0, "title": "a"}, {"start": 65.0, "title": "b"},
               {"start": 300.0, "title": "c"}]
    assert youtube_chapters(entries, 600) == ["0:00 a", "1:05 b", "5:00 c"]
    assert youtube_chapters(entries[:2], 600) == []                  # fewer than three
    assert youtube_chapters(entries, 305) == []                      # last one under 10 s
    assert youtube_chapters(entries, 4000)[2] == "0:05:00 c"         # long video format


class OutlineLLM:
    def __init__(self, parts):
        self.parts = parts

    def ask_json(self, name, system, user, attempts=5):
        return {"parts": self.parts}


def test_outline_accepts_parts_on_topic_starts():
    topics = long_topics()
    parts = [{"start": "00:00:00", "title": "A"}, {"start": "00:30:00", "title": "B"},
             {"start": "01:00:00", "title": "C"}]
    out = make_outline(OutlineLLM(parts), "", topics, 4800)
    assert [(p["start"], p["title"]) for p in out] == [(0.0, "A"), (1800.0, "B"), (3600.0, "C")]


@pytest.mark.parametrize("parts", [
    [{"start": "00:00:00", "title": "A"}, {"start": "00:31:00", "title": "B"},
     {"start": "01:00:00", "title": "C"}],                            # not a topic start
    [{"start": "00:00:00", "title": "A"}, {"start": "01:00:00", "title": "B"},
     {"start": "00:30:00", "title": "C"}],                            # out of order
    [{"start": "00:10:00", "title": "A"}, {"start": "00:30:00", "title": "B"},
     {"start": "01:00:00", "title": "C"}],                            # does not start at 0
    [{"start": "00:00:00", "title": "A"}, {"start": "00:30:00", "title": "B"}],
])
def test_outline_rejects_bad_parts(parts):
    assert make_outline(OutlineLLM(parts), "", long_topics(), 4800) is None


def test_outline_skipped_for_few_topics():
    assert make_outline(OutlineLLM([]), "", long_topics()[:5], 3000) is None


def test_outline_size():
    assert outline_size(900) == (3, 3, 6)
    assert outline_size(31526) == (15, 12, 18)


def test_merge_strips_kind_tag_copied_into_title():
    src = items(3)
    src[1]["kind"] = "ad"
    final, _ = merge_groups(FakeLLM(lambda c, e: {"topics": [
        {"start": x[1:9], "title": x[11:].split(" — ")[0], "summary": "m"} for x in e]}),
        "", src, STARTS, 30)
    assert [t["title"] for t in final] == ["T0", "T1", "T2"]


def test_merge_keeps_quote_and_kind_of_the_entry_it_starts_with():
    src = items(4)
    for i, t in enumerate(src):
        t.update(quote=f"q{i}", quote_at=t["start"] + 1, kind="ad" if i == 2 else "content")

    def merge_1_into_0(call, entries):
        res = echo(call, entries)
        del res["topics"][1]
        return res
    final, _ = merge_groups(FakeLLM(merge_1_into_0), "", src, STARTS, 30)
    assert [(t["title"], t["quote"], t["kind"]) for t in final] == [
        ("T0", "q0", "content"), ("T2", "q2", "ad"), ("T3", "q3", "content")]


def test_detect_lang():
    assert detect_lang(["Приветствие", "News"]) == "ru"
    assert detect_lang(["Intro", "News of the week"]) == "en"
