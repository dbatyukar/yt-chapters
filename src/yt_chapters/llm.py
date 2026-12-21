"""OpenAI-compatible chat client with retries and answer validation."""
import sys
import threading
import time

from .util import extract_json, log, write_json

MAX_TOKENS_CAP = 32768

# tokens spent by this run per model, as the servers report them (cached answers cost nothing)
USAGE = {}
_usage_lock = threading.Lock()
# primary requests in a row that had to go to the fallback before the primary is dropped
FALLBACK_STICKY = 3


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
    """Summary of USAGE, one line per model, or None if no LLM request was made."""
    if not USAGE:
        return None
    return "\n".join(
        f"llm: {m}: {u['requests']} requests, {u['prompt']:,} prompt tokens, "
        f"{u['completion']:,} completion tokens (reasoning included)"
        for m, u in USAGE.items())


class Endpoint:
    """One OpenAI-compatible server and model."""

    def __init__(self, base_url, api_key, model, timeout, limited):
        from openai import OpenAI

        self.client = OpenAI(base_url=base_url, api_key=api_key or "none",
                             timeout=timeout, max_retries=0)
        self.model = model
        self.limited = limited  # --rpm applies (the primary only)
        self.json_mode = True


class LLM:
    def __init__(self, args, logdir):
        if not (args.llm_base_url and args.llm_model):
            sys.exit("LLM is not configured: need --llm-base-url and --llm-model "
                     "(or LLM_BASE_URL / LLM_MODEL in the environment or --env-file)")
        self.primary = Endpoint(args.llm_base_url, args.llm_api_key, args.llm_model,
                                args.llm_timeout, limited=True)
        fb = getattr(args, "llm_fallback", None)
        self.fallback = (Endpoint(fb["LLM_BASE_URL"], fb.get("LLM_API_KEY"), fb["LLM_MODEL"],
                                  args.llm_timeout, limited=False) if fb else None)
        self.fallback_after = getattr(args, "fallback_after", 2)
        self.max_tokens = args.llm_max_tokens
        # Qwen-style switch understood by llama.cpp, vLLM and others; ignored elsewhere
        self.extra = ({"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}
                      if getattr(args, "llm_no_thinking", False) else {})
        RATE.set(getattr(args, "rpm", None))
        self.lock = threading.Lock()
        self.fell_back = 0          # requests in a row the primary could not serve
        self.primary_dropped = False
        self.logdir = logdir
        logdir.mkdir(exist_ok=True)

    def ask_json(self, name, system, user, attempts=5):
        """Chat call that must return a JSON object."""
        return self.ask(name, system, user, extract_json, attempts, json_answer=True)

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

    def ask(self, name, system, user, parse, attempts=5, json_answer=False):
        """Chat call whose answer goes through `parse`; retries on API errors and on
        answers `parse` rejects with ValueError.

        A truncated answer (thinking models spend part of the budget on reasoning)
        doubles max_tokens for the next attempt, up to MAX_TOKENS_CAP. With a fallback,
        `fallback_after` API errors in a row move the request there, with fresh attempts.
        """
        from openai import BadRequestError

        ep = self.fallback if self.primary_dropped else self.primary
        last, max_tokens, errors, attempt = None, self.max_tokens, 0, 0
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
                if ep.limited:
                    RATE.wait()
                resp = ep.client.chat.completions.create(**req, **self.extra)
            except BadRequestError as e:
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
                u = resp.usage
                if u:
                    write_json(self.logdir / f"{name}.usage.json",
                               {"model": ep.model, "prompt_tokens": u.prompt_tokens,
                                "completion_tokens": u.completion_tokens})
                with _usage_lock:
                    t = USAGE.setdefault(ep.model, {"requests": 0, "prompt": 0, "completion": 0})
                    t["requests"] += 1
                    t["prompt"] += (u and u.prompt_tokens) or 0
                    t["completion"] += (u and u.completion_tokens) or 0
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
