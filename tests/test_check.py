from yt_chapters.check import find_quote, foreign_words, normalize, transcript_words

SEGS = [
    {"start": 10.0, "text": "Привет всем, сегодня у нас эфир."},
    {"start": 20.0, "text": "Через три дня, 12-го числа, у меня свадьба!"},
    {"start": 30.0, "text": "Поэтому часть проектов я ставлю на паузу."},
]


def test_normalize():
    assert normalize("Ёлка, ЁЖ — и всё!") == "елка еж и все"


def test_find_quote_exact_ignoring_case_and_punctuation():
    assert find_quote("через три дня 12-го числа у меня свадьба", SEGS)["start"] == 20.0


def test_find_quote_across_segments_and_with_small_slips():
    assert find_quote("у меня свадьба. Поэтому часть проектов", SEGS)["start"] == 20.0
    assert find_quote("поэтому часть проектов я ставил на паузу", SEGS)["start"] == 30.0


def test_find_quote_rejects_invented_or_empty():
    assert find_quote("мы обсуждали выборы в парламент", SEGS) is None
    assert find_quote("", SEGS) is None
    assert find_quote(None, SEGS) is None
    assert find_quote("привет", SEGS) is None          # too short to prove anything


def test_foreign_words():
    vocab = transcript_words(SEGS + [{"start": 40.0, "text": "заходите на boosty"}])
    text = "Ведущий announcing новый ролик на boosty, YouTube и Boosty"
    assert foreign_words(text, vocab) == ["announcing"]
    assert foreign_words("Дом в Израиле: Israeliский флаг", vocab) == ["Israeliский"]
