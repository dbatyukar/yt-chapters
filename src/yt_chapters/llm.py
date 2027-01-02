"""OpenAI-compatible chat client with retries and answer validation."""
import contextlib
import json
import sys
import threading
import time
import urllib.request

from .util import extract_json, log, write_json

MAX_TOKENS_CAP = 32768

# tokens spent by this run per model, as the servers report them (cached answers cost nothing)
USAGE = {}
_usage_lock = threading.Lock()
# primary requests in a row that had to go to the fallback before the primary is dropped
FALLBACK_STICKY = 3
# an answer written in less than this many seconds was not really streamed
AT_ONCE = 0.1


class RateLimit:
    """Spaces request starts evenly: at most `rpm` per minute across all threads."""

    def __init__(self):
        self.lock = threading.Lock()
        self.interval = 0.0
        self.next = 0.0

    def set(self, rpm):
        self.interval = 60.0 / rpm if rpm else 0.0

    def wait(self):
        if not self.interval:
            return
        with self.lock:
            now = time.monotonic()
            start = max(now, self.next)
            self.next = start + self.interval
        if start > now:
            time.sleep(start - now)


# request limits per server and model, shared by all LLM objects of the run
_rates = {}
_slots = {}


def usage_line():
    """Summary of USAGE, one line per model, or None if no LLM request was made."""
    if not USAGE:
        return None
    return "\n".join(
        f"llm: {m}: {u['requests']} requests, {u['prompt']:,} prompt tokens, "
        f"{u['completion']:,} completion tokens (reasoning included)"
        + (f"; on average waited {u['wait'] / u['timed']:.0f} s for the first token, "
           f"then {u['tokens'] / u['writing']:.0f} tok/s per request"
           if u.get("timed") and u["writing"] else "")
        for m, u in USAGE.items())


def visible_tokens(usage, saw_reasoning):
    """Tokens that arrived in the stream: some servers think silently and only report
    the number of reasoning tokens, which must not count as generated after the wait."""
    n = (usage and usage.completion_tokens) or 0
    if not saw_reasoning:
        details = getattr(usage, "completion_tokens_details", None)
        n -= getattr(details, "reasoning_tokens", None) or 0
    return max(n, 0)


def speed_line(usage, t):
    """How fast one answer came: "3,420 tokens in 95 s (waited 40 s, then 62 tok/s)".

    The wait is the time to the first token: the server's queue and reading the prompt.
    """
    n = usage and usage.completion_tokens
    line = f"{n:,} tokens in {t['total']:.0f} s" if n else f"answered in {t['total']:.0f} s"
    if t["wait"] is None:
        if n and t["total"] > 0:
            line += f" ({n / t['total']:.0f} tok/s overall, the answer came all at once)"
        return line
    line += f" (waited {t['wait']:.0f} s"
    writing = t["total"] - t["wait"]
    if t["tokens"] and writing > 0:
        line += f", then {t['tokens'] / writing:.0f} tok/s"
    return line + ")"


# where servers put the context size in /v1/models (vLLM, llama.cpp/llama-swap, NVIDIA,
# OpenRouter, LiteLLM and others), checked in this order
CONTEXT_KEYS = ("max_model_len", "context_length", "max_context_length", "context_window",
                "limit.context", "top_provider.context_length", "meta.n_ctx",
                "max_input_tokens", "meta.n_ctx_train")


def _dig(obj, path):
    for part in path.split("."):
        if not isinstance(obj, dict):
            return None
        obj = obj.get(part)
    return obj


def context_window(base_url, api_key, model, timeout=20):
    """Context size the server reports for `model`, or None if it does not say."""
    req = urllib.request.Request(base_url.rstrip("/") + "/models",
                                 headers={"Authorization": f"Bearer {api_key or 'none'}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r).get("data", [])
    except (OSError, ValueError, AttributeError):
        return None
    for m in data:
        if isinstance(m, dict) and m.get("id") == model:
            for k in CONTEXT_KEYS:
                v = _dig(m, k)
                if isinstance(v, int) and v > 0:
                    return v
    return None


class Endpoint:
    """One OpenAI-compatible server and model."""

    def __init__(self, base_url, api_key, model, timeout, rpm=None, concurrency=None):
        from openai import OpenAI

        self.client = OpenAI(base_url=base_url, api_key=api_key or "none",
                             timeout=timeout, max_retries=0)
        self.model = model
        self.rate = _rates.setdefault((base_url, model), RateLimit())
        self.rate.set(rpm)
        # the primary needs no slots: the stages run no more threads than --concurrency
        self.slots = (_slots.setdefault((base_url, model), threading.Semaphore(concurrency))
                      if concurrency else contextlib.nullcontext())
        self.json_mode = True
        self.stream_usage = True  # stream_options.include_usage, dropped if refused

    def complete(self, req, extra):
        """Streamed chat completion: (text, finish_reason, usage, timing). Timing: "wait"
        is seconds to the first token (None if the answer came all at once), "total"
        seconds, "tokens" streamed.

        Streaming makes the timeout count silence between chunks instead of the whole
        answer, so long answers are not cut while tokens keep coming, and gateways that
        drop long silent requests see traffic.
        """
        so = {"stream_options": {"include_usage": True}} if self.stream_usage else {}
        parts, finish, usage, wait, saw_reasoning = [], None, None, None, False
        t0 = time.monotonic()
        for ch in self.client.chat.completions.create(**req, **extra, stream=True, **so):
            if getattr(ch, "usage", None):
                usage = ch.usage
            for c in ch.choices or []:
                # servers name the reasoning field differently
                reasoning = c.delta and (getattr(c.delta, "reasoning_content", None)
                                         or getattr(c.delta, "reasoning", None))
                saw_reasoning = saw_reasoning or bool(reasoning)
                if wait is None and c.delta and (reasoning or c.delta.content):
                    wait = time.monotonic() - t0
                if c.delta and c.delta.content:
                    parts.append(c.delta.content)
                if c.finish_reason:
                    finish = c.finish_reason
        total = time.monotonic() - t0
        if wait is not None and total - wait < AT_ONCE:
            wait = None  # the server held the answer back: the queue cannot be told apart
        return "".join(parts), finish, usage, {
            "wait": wait, "total": total,
            "tokens": visible_tokens(usage, saw_reasoning)}


class LLM:
    def __init__(self, args, logdir):
        if not (args.llm_base_url and args.llm_model):
            sys.exit("LLM is not configured: need --llm-base-url and --llm-model "
                     "(or LLM_BASE_URL / LLM_MODEL in the environment or --env-file)")
        self.primary = Endpoint(args.llm_base_url, args.llm_api_key, args.llm_model,
                                args.llm_timeout, rpm=getattr(args, "rpm", None))
        fb = getattr(args, "llm_fallback", None)
        self.fallback = (Endpoint(fb["LLM_BASE_URL"], fb.get("LLM_API_KEY"), fb["LLM_MODEL"],
                                  args.llm_timeout, rpm=fb.get("LLM_RPM"),
                                  concurrency=fb.get("LLM_CONCURRENCY")) if fb else None)
        self.fallback_after = getattr(args, "fallback_after", 2)
        self.max_tokens = args.llm_max_tokens
        # Qwen-style switch understood by llama.cpp, vLLM and others; ignored elsewhere
        self.extra = ({"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}
                      if getattr(args, "llm_no_thinking", False) else {})
        self.lock = threading.Lock()
        self.fell_back = 0          # requests in a row the primary could not serve
        self.primary_dropped = False
        self.logdir = logdir
        logdir.mkdir(exist_ok=True)

    def ask_json(self, name, system, user, attempts=5, max_tokens=None):
        """Chat call that must return a JSON object."""
        return self.ask(name, system, user, extract_json, attempts, json_answer=True,
                        max_tokens=max_tokens)

    def _switch(self, name, ep, errors):
        """Move a request from the primary to the fallback after `errors` API errors."""
        if not self.fallback or ep is self.fallback or errors < self.fallback_after:
            return ep
        with self.lock:
            self.fell_back += 1
            if self.fell_back >= FALLBACK_STICKY and not self.primary_dropped:
                self.primary_dropped = True
                log(f"llm: {self.primary.model} failed {self.fell_back} requests in a row; "
                    f"using {self.fallback.model} for the rest of the run")
        log(f"llm: {name}: {errors} errors from {self.primary.model}, "
            f"asking {self.fallback.model}")
        return self.fallback

    def ask(self, name, system, user, parse, attempts=5, json_answer=False, max_tokens=None):
        """Chat call whose answer goes through `parse`; retries on API errors and on
        answers `parse` rejects with ValueError.

        A truncated answer (thinking models spend part of the budget on reasoning)
        doubles max_tokens for the next attempt, up to MAX_TOKENS_CAP. With a fallback,
        `fallback_after` API errors in a row move the request there, with fresh attempts.
        """
        from openai import BadRequestError

        ep = self.fallback if self.primary_dropped else self.primary
        max_tokens = max_tokens or self.max_tokens
        cap = max(MAX_TOKENS_CAP, max_tokens)
        last, errors, attempt = None, 0, 0
        while attempt < attempts:
            attempt += 1
            kw = ({"response_format": {"type": "json_object"}}
                  if json_answer and ep.json_mode else {})
            req = {"model": ep.model, "max_tokens": max_tokens, "temperature": 0.2,
                   "messages": [{"role": "system", "content": system},
                                {"role": "user", "content": user}], **kw}
            write_json(self.logdir / f"{name}.request.json", req)
            truncated = False
            try:
                with ep.slots:
                    ep.rate.wait()
                    text, finish, u, timing = ep.complete(req, self.extra)
            except BadRequestError as e:
                if ep.stream_usage and "stream_options" in str(e):
                    log(f"llm: {name}: stream_options unsupported, retrying without it")
                    ep.stream_usage = False
                    continue
                if ep.json_mode and "response_format" in str(e):
                    log(f"llm: {name}: response_format unsupported, retrying without it")
                    ep.json_mode = False
                    continue
                raise
            except Exception as e:  # 429/5xx/timeouts/connection errors
                last = e
                # some servers report truncated structured output as a 5xx
                truncated = "finish_reason=length" in str(e)
                if not truncated:
                    errors += 1
                    new = self._switch(name, ep, errors)
                    if new is not ep:
                        ep, errors, attempt = new, 0, 0
                        continue
                    wait = min(120, 10 * 2 ** (attempt - 1))
                    log(f"llm: {name}: attempt {attempt} failed ({type(e).__name__}: "
                        f"{str(e)[:200]}), retry in {wait}s")
                    time.sleep(wait)
                    continue
            errors = 0
            if ep is self.primary:
                with self.lock:
                    self.fell_back = 0
            if not truncated:
                log(f"llm: {name}: {ep.model}: {speed_line(u, timing)}")
                if u:
                    write_json(self.logdir / f"{name}.usage.json",
                               {"model": ep.model, "prompt_tokens": u.prompt_tokens,
                                "completion_tokens": u.completion_tokens,
                                "wait_seconds": timing["wait"] and round(timing["wait"], 1),
                                "seconds": round(timing["total"], 1)})
                with _usage_lock:
                    t = USAGE.setdefault(ep.model, {"requests": 0, "prompt": 0, "completion": 0,
                                                    "timed": 0, "wait": 0.0, "writing": 0.0,
                                                    "tokens": 0})
                    t["requests"] += 1
                    t["prompt"] += (u and u.prompt_tokens) or 0
                    t["completion"] += (u and u.completion_tokens) or 0
                    if timing["tokens"] and timing["wait"] is not None:
                        t["timed"] += 1
                        t["wait"] += timing["wait"]
                        t["writing"] += timing["total"] - timing["wait"]
                        t["tokens"] += timing["tokens"]
                (self.logdir / f"{name}.response.txt").write_text(text)
                truncated = finish == "length"
            if truncated:
                last = RuntimeError(f"response truncated at max_tokens={max_tokens}")
                if max_tokens >= cap:
                    break
                max_tokens = min(max_tokens * 2, cap)
                log(f"llm: {name}: attempt {attempt}: {last}, retrying with {max_tokens}")
                continue
            try:
                return parse(text)
            except ValueError as e:
                last = e
                log(f"llm: {name}: attempt {attempt}: answer rejected ({e}), retrying")
        raise RuntimeError(f"{name}: gave up after {attempt} attempts: {last}")
