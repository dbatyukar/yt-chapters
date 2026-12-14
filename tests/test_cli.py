from yt_chapters.cli import parse_args
from yt_chapters.fetch import input_id, is_local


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
