import os

import pytest

from yt_chapters.util import extract_json, hms, load_env_file, parse_hms, slug, srt_time


@pytest.mark.parametrize("sec", [0, 59, 60, 3599, 3600, 31526])
def test_hms_roundtrip(sec):
    assert parse_hms(hms(sec)) == sec


def test_parse_hms_short_forms():
    assert parse_hms("05:30") == 330
    assert parse_hms("42") == 42
    assert parse_hms(" 01:00:01.5 ") == 3601.5
    with pytest.raises(ValueError):
        parse_hms("1:2:3:4")
    with pytest.raises(ValueError):
        parse_hms("abc")


def test_srt_time():
    assert srt_time(3723.456) == "01:02:03,456"


@pytest.mark.parametrize("text", [
    '{"topics": []}',
    'Sure!\n```json\n{"topics": []}\n```',
    '<think>{"not": "this"}</think>\n{"topics": []}',
    'prefix {"topics": []} suffix',
])
def test_extract_json_variants(text):
    assert extract_json(text) == {"topics": []}


@pytest.mark.parametrize("text", ["", "no json here", '{"topics": [}'])
def test_extract_json_errors(text):
    with pytest.raises(ValueError):
        extract_json(text)


def test_load_env_file_keeps_existing(tmp_path, monkeypatch):
    f = tmp_path / "llm.env"
    f.write_text("# comment\nLLM_MODEL='m1'\nLLM_BASE_URL=http://x/v1\n\n")
    monkeypatch.setenv("LLM_MODEL", "from-env")
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    load_env_file(f)
    assert os.environ["LLM_MODEL"] == "from-env"
    assert os.environ["LLM_BASE_URL"] == "http://x/v1"


def test_slug():
    assert slug("My podcast: ep 1") == "My_podcast_ep_1"
    assert slug("Афтерпати!") == "Афтерпати"
    assert slug("...") == "input"
