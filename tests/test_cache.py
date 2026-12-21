"""stage_topics reuses a window only while model, prompt and transcript stay the same."""
import json
from types import SimpleNamespace

import yt_chapters.topics as topics


class CountingLLM:
    calls = 0

    def __init__(self, args, logdir):
        pass

    def ask_json(self, name, system, user, attempts=5):
        CountingLLM.calls += 1
        return {"topics": [{"start": "00:00:00", "title": "t", "summary": "s",
                            "quote": "раз два три четыре пять", "kind": "content"}]}


def setup(tmp_path, text="раз два три четыре пять"):
    (tmp_path / "meta.json").write_text(json.dumps({"title": "x"}))
    segs = [{"start": float(i * 60), "end": float(i * 60 + 50), "text": text, "words": []}
            for i in range(40)]
    (tmp_path / "asr.json").write_text(json.dumps({"heads": {"e2e": segs}}))


def run(tmp_path, monkeypatch, model="m1"):
    monkeypatch.setattr(topics, "LLM", CountingLLM)
    CountingLLM.calls = 0
    args = SimpleNamespace(text_head="e2e", window_minutes=20, overlap_minutes=3,
                           force_stage=False, concurrency=1, llm_model=model,
                           llm_no_thinking=False)
    topics.stage_topics(tmp_path, args)
    return CountingLLM.calls


def test_windows_cached_until_inputs_change(tmp_path, monkeypatch):
    setup(tmp_path)
    assert run(tmp_path, monkeypatch) == 3            # 40 min: 3 windows
    assert run(tmp_path, monkeypatch) == 0            # all reused
    assert run(tmp_path, monkeypatch, model="m2") == 3
    setup(tmp_path, text="другой текст после нового распознавания")
    assert run(tmp_path, monkeypatch, model="m2") == 3
    monkeypatch.setattr(topics, "PASS1_SYSTEM", topics.PASS1_SYSTEM + " ")
    assert run(tmp_path, monkeypatch, model="m2") == 3


def test_quotes_checked_against_the_window(tmp_path, monkeypatch):
    setup(tmp_path)
    run(tmp_path, monkeypatch)
    stitched = json.loads((tmp_path / "topics" / "stitched.json").read_text())["topics"]
    assert stitched[0]["quote_at"] == 0.0 and stitched[0]["kind"] == "content"


def test_usage_line():
    from yt_chapters import llm

    saved = dict(llm.USAGE)
    try:
        llm.USAGE.clear()
        assert llm.usage_line() is None
        llm.USAGE["m"] = {"requests": 2, "prompt": 1500, "completion": 30000}
        assert llm.usage_line() == ("llm: m: 2 requests, 1,500 prompt tokens, "
                                    "30,000 completion tokens (reasoning included)")
    finally:
        llm.USAGE.clear()
        llm.USAGE.update(saved)


def test_whole_falls_back_to_windows_when_context_is_too_small(tmp_path, monkeypatch):
    from yt_chapters import topics

    segs = [{"start": float(t), "end": t + 30.0, "text": "слово " * 400}
            for t in range(0, 3600, 30)]
    (tmp_path / "topics").mkdir()
    monkeypatch.setattr(topics, "context_window", lambda *a: 32768)
    args = SimpleNamespace(llm_base_url="u", llm_api_key=None, llm_model="m",
                           llm_no_thinking=False)
    assert not topics.whole_topics(tmp_path, args, {"title": "t"}, segs, 3600.0)
