from types import SimpleNamespace

import pytest

from yt_chapters import fetch
from yt_chapters.cli import parse_args

AGE = ("ERROR: [youtube] x: Sign in to confirm your age. This video may be inappropriate for "
       "some users. Use --cookies-from-browser or --cookies for the authentication.")


def fake_runs(monkeypatch, *results):
    calls, results = [], list(results)

    def run(args, opts, capture):
        calls.append(args)
        return results.pop(0)
    monkeypatch.setattr(fetch, "run_ytdlp", run)
    return calls


def test_cookies_only_after_sign_in_error(monkeypatch):
    opts = SimpleNamespace(cookies_from_browser="firefox")
    calls = fake_runs(monkeypatch, (1, "", AGE), (0, "ok", ""))
    assert fetch.ytdlp(["u"], opts) == "ok"
    assert calls == [["u"], ["--cookies-from-browser", "firefox", "u"]]

    calls = fake_runs(monkeypatch, (0, "ok", ""))
    fetch.ytdlp(["u"], opts)
    assert calls == [["u"]]


def test_other_errors_do_not_use_cookies(monkeypatch):
    err = "WARNING: some formats need --cookies\nERROR: HTTP Error 403: Forbidden"
    calls = fake_runs(monkeypatch, (1, "", err))
    with pytest.raises(SystemExit, match="often breaks"):
        fetch.ytdlp(["u"], SimpleNamespace(cookies_from_browser="firefox"))
    assert len(calls) == 1


def test_hint_without_the_option(monkeypatch):
    calls = fake_runs(monkeypatch, (1, "", AGE))
    with pytest.raises(SystemExit, match="signed-in account"):
        fetch.ytdlp(["u"], SimpleNamespace(cookies_from_browser=None))
    assert len(calls) == 1


def test_option_and_environment(monkeypatch):
    monkeypatch.setenv("YT_COOKIES_FROM_BROWSER", "firefox")
    assert parse_args(["u"]).cookies_from_browser == "firefox"
    assert parse_args(["u", "--cookies-from-browser", "chrome"]).cookies_from_browser == "chrome"
