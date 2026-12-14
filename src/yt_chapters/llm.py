"""OpenAI-compatible chat client that insists on a JSON object answer."""
import sys
import time

from .util import extract_json, log, write_json

MAX_TOKENS_CAP = 32768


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
        self.logdir = logdir
        logdir.mkdir(exist_ok=True)

    def ask_json(self, name, system, user, attempts=5):
        """Chat call that must return a JSON object; retries on API and parse errors.

        A truncated answer (thinking models spend part of the budget on reasoning)
        doubles max_tokens for the next attempt, up to MAX_TOKENS_CAP.
        """
        from openai import BadRequestError

        last, max_tokens = None, self.max_tokens
        for attempt in range(1, attempts + 1):
            kw = {"response_format": {"type": "json_object"}} if self.json_mode else {}
            req = {"model": self.model, "max_tokens": max_tokens, "temperature": 0.2,
                   "messages": [{"role": "system", "content": system},
                                {"role": "user", "content": user}], **kw}
            write_json(self.logdir / f"{name}.request.json", req)
            truncated = False
            try:
                resp = self.client.chat.completions.create(**req)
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
                return extract_json(text)
            except ValueError as e:
                last = e
                log(f"llm: {name}: attempt {attempt}: unparseable response ({e}), retrying")
        raise RuntimeError(f"{name}: gave up after {attempt} attempts: {last}")
