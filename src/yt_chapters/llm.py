"""OpenAI-compatible chat client with retries and answer validation."""
import sys
import threading
import time

from .util import extract_json, log, write_json

MAX_TOKENS_CAP = 32768

# tokens spent by this run, as the server reports them (cached answers cost nothing)
USAGE = {"requests": 0, "prompt": 0, "completion": 0}
_usage_lock = threading.Lock()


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


RATE = RateLimit()


def usage_line():
    """One-line summary of USAGE, or None if no LLM request was made."""
    if not USAGE["requests"]:
        return None
    return (f"llm: {USAGE['requests']} requests, {USAGE['prompt']:,} prompt tokens, "
            f"{USAGE['completion']:,} completion tokens (reasoning included)")


class LLM:
    def __init__(self, args, logdir):
        from openai import OpenAI

        if not (args.llm_base_url and args.llm_model):
            sys.exit("LLM is not configured: need --llm-base-url and --llm-model "
                     "(or LLM_BASE_URL / LLM_MODEL in the environment or --env-file)")
        self.client = OpenAI(base_url=args.llm_base_url, api_key=args.llm_api_key or "none",
                             timeout=args.llm_timeout, max_retries=0)
        self.model = args.llm_model
        self.max_tokens = args.llm_max_tokens
        self.json_mode = True
        # Qwen-style switch understood by llama.cpp, vLLM and others; ignored elsewhere
        self.extra = ({"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}
                      if getattr(args, "llm_no_thinking", False) else {})
        RATE.set(getattr(args, "rpm", None))
        self.logdir = logdir
        logdir.mkdir(exist_ok=True)

    def ask_json(self, name, system, user, attempts=5):
        """Chat call that must return a JSON object."""
        return self.ask(name, system, user, extract_json, attempts, json_answer=True)

    def ask(self, name, system, user, parse, attempts=5, json_answer=False):
        """Chat call whose answer goes through `parse`; retries on API errors and on
        answers `parse` rejects with ValueError.

        A truncated answer (thinking models spend part of the budget on reasoning)
        doubles max_tokens for the next attempt, up to MAX_TOKENS_CAP.
        """
        from openai import BadRequestError

        last, max_tokens = None, self.max_tokens
        for attempt in range(1, attempts + 1):
            kw = ({"response_format": {"type": "json_object"}}
                  if json_answer and self.json_mode else {})
            req = {"model": self.model, "max_tokens": max_tokens, "temperature": 0.2,
                   "messages": [{"role": "system", "content": system},
                                {"role": "user", "content": user}], **kw}
            write_json(self.logdir / f"{name}.request.json", req)
            truncated = False
            try:
                RATE.wait()
                resp = self.client.chat.completions.create(**req, **self.extra)
            except BadRequestError as e:
                if self.json_mode and "response_format" in str(e):
                    log(f"llm: {name}: response_format unsupported, retrying without it")
                    self.json_mode = False
                    continue
                raise
            except Exception as e:  # 429/5xx/timeouts/connection errors
                last = e
                # some servers report truncated structured output as a 5xx
                truncated = "finish_reason=length" in str(e)
                if not truncated:
                    wait = min(120, 10 * 2 ** (attempt - 1))
                    log(f"llm: {name}: attempt {attempt} failed ({type(e).__name__}: "
                        f"{str(e)[:200]}), retry in {wait}s")
                    time.sleep(wait)
                    continue
            if not truncated:
                u = resp.usage
                if u:
                    write_json(self.logdir / f"{name}.usage.json",
                               {"prompt_tokens": u.prompt_tokens,
                                "completion_tokens": u.completion_tokens})
                with _usage_lock:
                    USAGE["requests"] += 1
                    USAGE["prompt"] += (u and u.prompt_tokens) or 0
                    USAGE["completion"] += (u and u.completion_tokens) or 0
                text = resp.choices[0].message.content or ""
                (self.logdir / f"{name}.response.txt").write_text(text)
                truncated = resp.choices[0].finish_reason == "length"
            if truncated:
                last = RuntimeError(f"response truncated at max_tokens={max_tokens}")
                if max_tokens >= MAX_TOKENS_CAP:
                    break
                max_tokens = min(max_tokens * 2, MAX_TOKENS_CAP)
                log(f"llm: {name}: attempt {attempt}: {last}, retrying with {max_tokens}")
                continue
            try:
                return parse(text)
            except ValueError as e:
                last = e
                log(f"llm: {name}: attempt {attempt}: answer rejected ({e}), retrying")
        raise RuntimeError(f"{name}: gave up after {attempt} attempts: {last}")
