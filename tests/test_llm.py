import sys
from types import SimpleNamespace as NS

import pytest

from yt_chapters import llm


class FakeCompletions:
    def __init__(self, fails, answer="ok"):
        self.fails, self.answer, self.calls = fails, answer, 0

    def create(self, **req):
        self.calls += 1
        if self.calls <= self.fails:
            raise TimeoutError("slow")
        assert req["stream"]
        half = len(self.answer) // 2
        return iter([
            NS(usage=None, choices=[NS(delta=NS(content=self.answer[:half]), finish_reason=None)]),
            NS(usage=None, choices=[NS(delta=NS(content=self.answer[half:]),
                                       finish_reason="stop")]),
            NS(usage=NS(prompt_tokens=10, completion_tokens=5), choices=[]),
        ])


def make(tmp_path, monkeypatch, primary_fails, fallback=True):
    # CI installs no openai package: the clients are replaced below anyway
    monkeypatch.setitem(sys.modules, "openai", NS(
        OpenAI=lambda **kw: None, BadRequestError=type("BadRequestError", (Exception,), {})))
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    monkeypatch.setattr(llm, "USAGE", {})
    args = NS(llm_base_url="http://a/v1", llm_api_key=None, llm_model="free",
              llm_timeout=10, llm_max_tokens=100, rpm=None, fallback_after=2,
              llm_fallback={"LLM_BASE_URL": "http://b/v1", "LLM_MODEL": "paid"}
              if fallback else None)
    client = llm.LLM(args, tmp_path / "llm")
    p = FakeCompletions(primary_fails, "from free")
    client.primary.client = NS(chat=NS(completions=p))
    f = FakeCompletions(0, "from paid")
    if client.fallback:
        client.fallback.client = NS(chat=NS(completions=f))
    return client, p, f


def test_no_fallback_keeps_retrying(tmp_path, monkeypatch):
    c, p, _ = make(tmp_path, monkeypatch, primary_fails=3, fallback=False)
    assert c.ask("x", "s", "u", str) == "from free"
    assert p.calls == 4


def test_request_moves_to_fallback_after_errors(tmp_path, monkeypatch):
    c, p, f = make(tmp_path, monkeypatch, primary_fails=2)
    assert c.ask("x", "s", "u", str) == "from paid"
    assert (p.calls, f.calls) == (2, 1)
    assert set(llm.USAGE) == {"paid"}
    # the primary works again: the next request uses it
    assert c.ask("y", "s", "u", str) == "from free"


def test_primary_dropped_after_repeated_failures(tmp_path, monkeypatch):
    c, p, f = make(tmp_path, monkeypatch, primary_fails=10 ** 6)
    for i in range(llm.FALLBACK_STICKY):
        assert c.ask(f"x{i}", "s", "u", str) == "from paid"
    calls = p.calls
    assert c.primary_dropped
    assert c.ask("next", "s", "u", str) == "from paid"
    assert p.calls == calls                      # the primary is not asked any more


def test_rejected_answers_do_not_switch(tmp_path, monkeypatch):
    c, p, f = make(tmp_path, monkeypatch, primary_fails=0)

    def reject(a):
        raise ValueError("bad")
    with pytest.raises(RuntimeError):
        c.ask("x", "s", "u", reject, attempts=3)
    assert (p.calls, f.calls) == (3, 0)


def test_fallback_keeps_its_own_limits(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(llm, "_rates", {})
    monkeypatch.setattr(llm, "_slots", {})
    c, _, _ = make(tmp_path, monkeypatch, primary_fails=10 ** 6)
    c.fallback = llm.Endpoint("http://b/v1", None, "paid", 10, rpm=60, concurrency=2)
    assert (c.primary.rate.interval, c.fallback.rate.interval) == (0, 1)
    lock, gate, now, peak = threading.Lock(), threading.Event(), [0], [0]

    class Busy(FakeCompletions):
        def create(self, **req):
            with lock:
                now[0] += 1
                peak[0] = max(peak[0], now[0])
            gate.wait(0.05)
            with lock:
                now[0] -= 1
            return super().create(**req)

    c.fallback.client = NS(chat=NS(completions=Busy(0, "from paid")))
    with ThreadPoolExecutor(6) as ex:
        assert set(ex.map(lambda i: c.ask(f"r{i}", "s", "u", str), range(6))) == {"from paid"}
    assert peak[0] == 2


def test_speed_is_logged_with_the_reasoning_counted(tmp_path, monkeypatch, capsys):
    c, p, _ = make(tmp_path, monkeypatch, primary_fails=0)
    clock = [0.0]
    monkeypatch.setattr(llm, "time", NS(monotonic=lambda: clock[0], sleep=lambda s: None))

    def chunk(seconds, usage=None, **delta):
        clock[0] += seconds
        delta = {"content": None, **delta}
        return NS(usage=usage, choices=[NS(delta=NS(**delta), finish_reason=None)])

    def stream(**req):
        yield chunk(1, role="assistant")                 # not a token yet
        yield chunk(39, reasoning_content="hmm")
        yield chunk(60, content="ok", usage=NS(prompt_tokens=10, completion_tokens=3500))

    p.create = stream
    assert c.ask("x", "s", "u", str) == "ok"
    out = capsys.readouterr()
    assert ("llm: x: free: 3,500 tokens in 100 s (waited 40 s, then 58 tok/s)"
            in out.out + out.err)
    assert "waited 40 s for the first token, then 58 tok/s per request" in llm.usage_line()


def test_speed_without_usage():
    timing = {"wait": 2.0, "total": 12.3, "tokens": llm.visible_tokens(None, False)}
    assert llm.speed_line(None, timing) == "answered in 12 s (waited 2 s)"


def test_silent_reasoning_does_not_inflate_the_speed():
    u = NS(completion_tokens=1000, completion_tokens_details=NS(reasoning_tokens=900))
    assert llm.visible_tokens(u, saw_reasoning=False) == 100
    assert llm.visible_tokens(u, saw_reasoning=True) == 1000


def test_answer_sent_all_at_once(tmp_path, monkeypatch, capsys):
    c, p, _ = make(tmp_path, monkeypatch, primary_fails=0)
    clock = [0.0]
    monkeypatch.setattr(llm, "time", NS(monotonic=lambda: clock[0], sleep=lambda s: None))

    def stream(**req):
        clock[0] += 50
        yield NS(usage=None, choices=[NS(delta=NS(content="ok"), finish_reason=None)])
        clock[0] += 0.002
        yield NS(usage=NS(prompt_tokens=10, completion_tokens=8000), choices=[])

    p.create = stream
    assert c.ask("x", "s", "u", str) == "ok"
    out = capsys.readouterr()
    assert ("8,000 tokens in 50 s (160 tok/s overall, the answer came all at once)"
            in out.out + out.err)
    assert "on average" not in llm.usage_line()
