import pytest

from yt_chapters.text import check_edit, fallback, pieces
from yt_chapters.topics import render_markdown

RAW = ("Ну вот я, короче, я вчера, значит, пошёл, ну, в магазин этот, как его, ну который "
       "на углу, и там, блять, короче, цены, ну цены такие, что я просто охуел, как бы. Да. "
       "Вот. И я думаю, ну, а чё, ну, может, это я один такой, а может, нет.")
EDIT = ("Вчера пошёл в магазин на углу, а там такие цены, что я просто охуел. И думаю: "
        "может, это я один такой, а может, и нет.")


def test_check_edit_accepts_an_edit():
    assert check_edit(RAW, f"<think>hmm</think>\n{EDIT}\n\n\n") == EDIT


@pytest.mark.parametrize("bad", [
    "",
    "Короче, он сходил в магазин.",                                # summary, too short
    RAW + " " + RAW,                                                # loop, too long
    "Июль 1960 года. Конго только что провозгласило независимость от Бельгии, " * 2,
])
def test_check_edit_rejects(bad):
    with pytest.raises(ValueError):
        check_edit(RAW, bad)


def test_check_edit_rejects_a_wall_of_text():
    raw = " ".join([RAW] * 10)
    with pytest.raises(ValueError, match="paragraph"):
        check_edit(raw, " ".join([EDIT] * 14))
    assert check_edit(raw, "\n\n".join([EDIT] * 14))


def test_pieces_split_long_topics():
    segs = [{"start": float(t), "text": f"s{t}"} for t in range(0, 1200, 30)]
    assert len(pieces(segs, 0, 300)) == 1
    parts = pieces(segs, 0, 1200)                       # 20 min -> about 8-minute pieces
    assert len(parts) == 2 and parts[0].startswith("s0") and parts[1].endswith("s1170")
    assert pieces(segs, 5000, 6000) == []


def test_fallback_makes_paragraphs():
    out = fallback(" ".join([RAW] * 6))
    assert "\n\n" in out and all(len(p) < 800 for p in out.split("\n\n"))


def test_markdown_full_text_section():
    meta = {"id": "abc", "title": "Эфир", "extractor_key": "Youtube", "duration": 700}
    topics = [{"start": 0.0, "end": 300.0, "title": "Приветствие", "summary": "...",
               "quote_at": 1.0, "text": "Всем привет."},
              {"start": 300.0, "end": 700.0, "title": "Новости", "summary": "...",
               "quote_at": 301.0, "text": "Новости такие.\n\nВторой абзац."}]
    md = render_markdown(meta, topics, None, [], 1, unedited=1)
    body = md.split("\n## Текст\n")[1]
    assert "#### [00:05:00](https://youtu.be/abc?t=300) Новости\n\nНовости такие." in body
    assert "кусков текста без правки: 1" in md
    assert "## Текст" not in render_markdown(meta, [dict(t, text=None) for t in topics],
                                            None, [], 1)
