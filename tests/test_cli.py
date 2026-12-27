import pytest

from yt_chapters.cli import already_done, cleanup, parse_args, restore_cache
from yt_chapters.fetch import BOT_HINT, UPDATE_HINT, hint, input_id, is_local


def test_llm_settings_from_env_file_and_openai_fallback(tmp_path, monkeypatch):
    for k in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "OPENAI_BASE_URL", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    env = tmp_path / "llm.env"
    env.write_text("LLM_BASE_URL=http://local/v1\nLLM_MODEL=m\n")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    a = parse_args(["https://youtu.be/x", "--env-file", str(env)])
    assert (a.llm_base_url, a.llm_model, a.llm_api_key) == ("http://local/v1", "m", "sk-test")
    a = parse_args(["u", "--env-file", str(env), "--llm-model", "cli"])
    assert a.llm_model == "cli"


def test_local_input(tmp_path):
    f = tmp_path / "Episode 12: guests.mp3"
    f.write_bytes(b"")
    assert is_local(str(f))
    assert input_id(str(f)) == "Episode_12_guests"
    assert not is_local("https://www.youtube.com/watch?v=x")


def make_run_folder(d):
    for name in ("source.webm", "source.info.json", "meta.json", "audio16k.wav", "asr.json",
                 "transcript.e2e.txt", "transcript.raw.srt", "topics.json", "topics.md",
                 "notes.txt"):
        (d / name).write_text("x")
    for sub in ("topics", "llm"):
        (d / sub).mkdir()
        (d / sub / "a.json").write_text("x")


def test_cleanup_leaves_only_results_and_foreign_files(tmp_path):
    make_run_folder(tmp_path)
    cleanup(tmp_path, keep_json=False)
    assert sorted(p.name for p in tmp_path.iterdir()) == [".cache", "notes.txt", "topics.md"]
    assert sorted(p.name for p in (tmp_path / ".cache").iterdir()) == [
        "asr.json", "meta.json", "topics"]


def test_cleanup_keeps_json_when_asked(tmp_path):
    make_run_folder(tmp_path)
    cleanup(tmp_path, keep_json=True)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        ".cache", "notes.txt", "topics.json", "topics.md"]


def test_cache_comes_back_and_counts_as_done(tmp_path):
    make_run_folder(tmp_path)
    cleanup(tmp_path, keep_json=False)
    assert already_done(tmp_path, parse_args(["u"]))
    assert not already_done(tmp_path, parse_args(["u", "--text"]))   # no text section yet
    restore_cache(tmp_path)
    assert not (tmp_path / ".cache").exists()
    assert (tmp_path / "asr.json").exists() and (tmp_path / "topics" / "a.json").exists()


def test_youtube_id_from_url_without_network():
    for url in ("https://www.youtube.com/watch?v=mvnMg8dRpIw",
                "https://youtube.com/watch?feature=share&v=mvnMg8dRpIw&t=10",
                "https://youtu.be/mvnMg8dRpIw?si=abc",
                "https://www.youtube.com/live/mvnMg8dRpIw",
                "https://m.youtube.com/shorts/mvnMg8dRpIw"):
        assert input_id(url) == "mvnMg8dRpIw"


def test_bot_check_gets_its_own_hint():
    err = "ERROR: [youtube] x: Sign in to confirm you’re not a bot. This helps"
    assert hint(err) == BOT_HINT
    assert hint("ERROR: Unsupported URL") == UPDATE_HINT


def test_already_done(tmp_path):
    (tmp_path / "topics.md").write_text("x")
    assert already_done(tmp_path, parse_args(["u"]))
    assert not already_done(tmp_path, parse_args(["u", "--json"]))       # json was not kept
    assert not already_done(tmp_path, parse_args(["u", "--from", "topics"]))
    assert not already_done(tmp_path, parse_args(["u", "--until", "asr"]))
    (tmp_path / "asr.json").write_text("x")                               # unfinished run
    assert not already_done(tmp_path, parse_args(["u"]))


def test_limits_from_env_file_and_command_line(tmp_path, monkeypatch):
    env, fb = tmp_path / "a.env", tmp_path / "b.env"
    base = "LLM_BASE_URL=http://x/v1\nLLM_MODEL=m\n"
    env.write_text(base + "LLM_CONCURRENCY=8\nLLM_RPM=20\n")
    fb.write_text(base + "LLM_CONCURRENCY=3\nLLM_RPM=5\n")

    def limits(*argv):
        # load_env_file writes to os.environ: start every case clean, restore after the test
        for k in ("LLM_BASE_URL", "LLM_MODEL", "LLM_CONCURRENCY", "LLM_RPM"):
            monkeypatch.setenv(k, "")
            monkeypatch.delenv(k)
        a = parse_args(["u", *argv])
        return a.concurrency, a.rpm, a.llm_fallback

    e = ("--env-file", str(env))
    assert limits() == (1, None, None)
    assert limits(*e) == (8, 20, None)
    assert limits(*e, "--concurrency", "2", "--rpm", "7") == (2, 7, None)
    assert limits(*e, "--rpm", "0") == (8, 0, None)
    c, rpm, f = limits(*e, "--fallback-env-file", str(fb))
    assert (c, rpm, f["LLM_CONCURRENCY"], f["LLM_RPM"]) == (8, 20, 3, 5)
    for bad in ("LLM_RPM=fast", "LLM_CONCURRENCY=0", "LLM_RPM=nan"):
        env.write_text(base + bad + "\n")
        with pytest.raises(SystemExit):
            limits(*e)
