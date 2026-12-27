import json
from types import SimpleNamespace

import pytest

from yt_chapters import asr, cli, fetch, text, topics

URL = "https://www.youtube.com/watch?v=xxxxxxxxxxx"


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Runs main() with fake stages; `lengths` are the audio lengths of successive downloads."""
    calls, state = [], {}

    def fake_fetch(d, args):
        calls.append("fetch")
        state["seconds"] = state["lengths"].pop(0)
        (d / "source.webm").write_text("x")
        (d / "meta.json").write_text(json.dumps({"duration": 7652, "webpage_url": URL}))

    def fake_convert(d, args):
        calls.append("audio")
        (d / "audio16k.wav").write_text(str(state["seconds"]))
        return state["seconds"]

    def fake_asr(d, args):
        calls.append("asr")
        write_asr(d, float((d / "audio16k.wav").read_text()))

    monkeypatch.setattr(fetch, "stage_fetch", fake_fetch)
    monkeypatch.setattr(fetch, "convert_audio", fake_convert)
    monkeypatch.setattr(fetch, "probe_duration", lambda p: float(p.read_text()))
    monkeypatch.setattr(asr, "stage_asr", fake_asr)
    monkeypatch.setattr(topics, "stage_topics", lambda d, a: calls.append("topics"))
    monkeypatch.setattr(topics, "stage_merge",
                        lambda d, a: (d / "topics.md").write_text("new"))
    monkeypatch.setattr(text, "stage_text", lambda d, a: None)
    monkeypatch.setattr(cli, "check_tools", lambda: None)

    def go(lengths, *argv):
        calls.clear()
        state["lengths"] = list(lengths)
        cli.main([URL, "--out", str(tmp_path), "--llm-model", "m",
                  "--llm-base-url", "http://localhost/v1", *argv])
        return list(calls)
    return SimpleNamespace(go=go, calls=calls, d=tmp_path)


def write_asr(folder, seconds):
    (folder / "asr.json").write_text(json.dumps(
        {"model": "v4_rnnt", "language": None, "device": "cpu",
         "audio_seconds": seconds, "heads": {}}, indent=1))


def finished(d, seconds):
    cache = d / ".cache"
    cache.mkdir()
    (cache / "meta.json").write_text(json.dumps({"duration": 7652, "webpage_url": URL}))
    write_asr(cache, seconds)
    (d / "topics.md").write_text("old")


def test_missing_seconds():
    meta = {"duration": 7652}
    assert fetch.missing_seconds(2052.8, meta) == pytest.approx(5599.2)
    assert not fetch.missing_seconds(7651.6, meta)
    assert not fetch.missing_seconds(600, meta, limit_minutes=10)
    assert fetch.missing_seconds(300, meta, limit_minutes=10)
    assert fetch.missing_seconds(10, {"duration": 20})
    assert not fetch.missing_seconds(10, {"duration": None})


def test_complete_audio_is_downloaded_once(run):
    assert run.go([7652]) == ["fetch", "audio", "asr", "topics"]


def test_short_audio_is_downloaded_again(run):
    assert run.go([2052, 7652]) == ["fetch", "audio", "fetch", "audio", "asr", "topics"]


def test_short_twice_stops_before_asr_and_next_run_downloads(run):
    with pytest.raises(SystemExit, match="incomplete after two downloads"):
        run.go([2052, 2052])
    assert run.calls == ["fetch", "audio", "fetch", "audio"]
    assert run.go([7652]) == ["fetch", "audio", "asr", "topics"]


@pytest.mark.parametrize("argv", [(), ("--from", "audio"), ("--from", "asr"),
                                  ("--from", "topics"), ("--from", "merge"), ("--from", "text")])
def test_rerun_redoes_incomplete_result(run, argv):
    finished(run.d, 2052.8135)
    assert run.go([7652], *argv) == ["fetch", "audio", "asr", "topics"]
    assert (run.d / "topics.md").read_text() == "new"


def test_rerun_keeps_complete_transcript(run):
    finished(run.d, 7651.9)
    assert run.go([]) == []
    assert run.go([], "--from", "topics") == ["topics"]


def test_local_file_only_warns(tmp_path, monkeypatch, capsys):
    src = tmp_path / "talk.mp4"
    src.write_text("x")
    (tmp_path / "meta.json").write_text(json.dumps({"duration": 100, "webpage_url": None}))
    monkeypatch.setattr(fetch, "convert_audio", lambda d, a: 50)
    args = SimpleNamespace(source=str(src), limit_minutes=None)
    fetch.stage_audio(tmp_path, args)
    out = capsys.readouterr()
    assert "warning" in out.out + out.err
    write_asr(tmp_path, 50)
    assert not fetch.saved_audio_is_short(tmp_path, args)
