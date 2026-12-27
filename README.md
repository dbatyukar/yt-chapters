# yt-chapters

[Русская версия](README.ru.md)

Turns a long podcast or stream (YouTube link or local file) into **one text file** with
a table of contents: a short list of large parts, ready to paste into the YouTube
description as chapters, and under it every topic with its time range, title and a short
summary.

Built for multi-hour Russian and English talk shows: an 8h45m stream is transcribed in
about two minutes on a mid-range GPU, then any OpenAI-compatible LLM splits it into topics.

Example: [`examples/CHBBCEOl-UE/topics.md`](examples/CHBBCEOl-UE/topics.md), an
8h45m stream of the «Шум Котомодерна» channel, made with `--text`, so it ends with
the full edited text of the stream. The text took 148 requests to Qwen4-35B-A3B with
reasoning: about 280 thousand prompt tokens and 480 thousand completion tokens, most of
them reasoning.

```
0:00:00 Приветствие, свадьба и планы
0:10:29 День сурка и декабрьские бюджеты
0:16:24 Блокада фронта и инфопузырь
...

### [00:00:00](https://youtu.be/CHBBCEOl-UE?t=0) Приветствие, свадьба и планы

- [00:00:00–00:03:37](https://youtu.be/CHBBCEOl-UE?t=0) **Приветствие, плейлист и ритуальное «мяу»** · _приветствия_
  Стример здоровается с аудиторией, включает вступительный плейлист, ...
- [00:03:37–00:05:13](https://youtu.be/CHBBCEOl-UE?t=217) **Свадьба через три дня и мем про туркмена**
  Говорит, что до свадьбы остались считаные дни и всё это время приходится ставить дела на паузу; ...
```

## What you get

One file, `topics.md`:

1. a header with the source, duration and counts;
2. **chapters for the YouTube description**: a few large parts (about two per hour,
   3–15) as `0:00:00 Title` lines, following YouTube's chapter rules;
3. **topics in detail**, grouped under those parts: time range linked to that moment of
   the video, title, a 1–2 sentence summary. Ads, donations, greetings and technical
   breaks are tagged (`--hide-filler` leaves them out);
4. **⚠ marks** where a summary is not backed by the transcript: for every topic the LLM
   gives a verbatim quote, which is looked up in the transcript; Russian summaries are
   also checked for English words that were never said;
5. the author's own chapters, if the video has them, for comparison;
6. with `--text`, **the full text**: the transcript of every topic rewritten by the LLM
   into readable prose, the way a magazine prints an interview. Filler words,
   repetitions and false starts go, the speaker's voice, swearing included, stays;
   questions from the chat and other people's lines start with a dash. Nothing is
   added and nothing is retold: each piece is compared with the transcript, and one the
   model failed on (a summary instead of an edit, the transcript returned as is, a
   wall of text) is requested again and finally kept as transcribed. Speakers are not
   identified: there is no diarization, names appear only where the text makes them
   obvious. This costs as much LLM output as the transcript is long: about an hour
   for an 8-hour stream on a fast API, many hours on a local reasoning model
   (`--llm-no-thinking` makes it several times faster; how much quality suffers depends on
   the model, so try it on a short piece with `--limit-minutes` first).

`--json` adds `topics.json` with the same data, quotes and their timestamps included.

## How it works

| Stage | What happens | Files kept with `--debug` |
|---|---|---|
| fetch | yt-dlp downloads **only the audio track** and metadata; a local file is linked instead | `source.*`, `meta.json` |
| audio | ffmpeg converts it to 16 kHz mono | `audio16k.wav` |
| asr | [GigaAM-v4](https://github.com/salute-developers/GigaAM) with its built-in VAD; two outputs: punctuated (`e2e`) and raw lowercase (`raw`), word-level timestamps | `asr.json`, `transcript.{e2e,raw}.{txt,srt}` |
| topics | the transcript is cut into 20-minute windows overlapping by 3 minutes; the LLM splits every window into topics, each with a quote and a kind (content, ad, donations...); quotes are checked against the transcript; each window "owns" the topics that start in its central part, so seams do not produce duplicates | `topics/pass1_NNN.json`, `topics/stitched.json` |
| merge | the LLM, in groups of 30 entries, merges neighbouring entries about the same subject and makes titles consistent (a group with an invalid answer is kept as stitched); then one more request groups the topics into large parts | `topics/merged.json`, `topics.json`, `topics.md` |
| text | only with `--text`: every topic (longer ones in ~8-minute pieces) is edited into readable text and checked against the transcript | `text/NNN_KK.json` |

By default only `topics.md` is left in the output folder (plus `topics.json` with
`--json`). With `--debug` everything above stays, including every LLM request and answer
in `llm/`. Intermediate files are removed only after a successful full run: if a run fails
or stops early (`--until`), a rerun skips the completed stages. The small and costly part
(`meta.json`, `asr.json`, topic and text caches, a few MB) moves to a hidden `.cache`
folder, so a later run with `--text`, `--json` or another LLM needs neither a new
download nor speech recognition.

LLM answers are cached by a fingerprint of everything that shapes them: the model, the
prompt and the transcript text. A rerun after an interruption continues from the first
unfinished window; after you change the model or a prompt, exactly the affected answers
are recomputed.

The LLM only sees text produced by the speech recognizer and does not "fix" the
transcript; the quote check shows where its summary may have drifted from what was said.

## Requirements

- Linux or macOS (Windows is not supported; WSL should work);
- `ffmpeg` (with `ffprobe`);
- a JavaScript runtime for yt-dlp on YouTube: [deno](https://deno.com) (recommended), node or bun;
- [uv](https://docs.astral.sh/uv/) (recommended) or Python 3.10–3.13 with venv/pip;
- an NVIDIA GPU is recommended but optional: GigaAM-v4 needs about 1.5 GB of VRAM;
- access to an OpenAI-compatible chat API: OpenAI, OpenRouter, NVIDIA NIM, LiteLLM,
  a local llama.cpp / vLLM / Ollama server, etc.

## Installation

```bash
curl -LsSf https://raw.githubusercontent.com/dbatyukar/yt-chapters/main/install.sh | bash
# or from a clone
git clone https://github.com/dbatyukar/yt-chapters && cd yt-chapters && ./install.sh
```

The installer creates its own environment in `~/.local/share/yt-chapters` and links the
`yt-chapters` command into `~/.local/bin`. By default it installs the latest versions of
all dependencies; PyTorch is picked to match your NVIDIA driver (CPU build without one).

| Option | Meaning |
|---|---|
| `--system-packages` | reuse Python packages already installed in the system (e.g. your own PyTorch build); only missing packages are installed |
| `--python PY` | interpreter or version for the environment (default 3.12 with uv) |
| `--update` | upgrade yt-chapters and all dependencies (yt-dlp especially: YouTube changes often) |
| `--uninstall` | remove the environment and the command (models stay in `~/.cache/gigaam`) |

Locations can be changed with `YT_CHAPTERS_HOME` and `YT_CHAPTERS_BIN`.
GigaAM weights (~0.5 GB) are downloaded on first run.

## LLM settings

Put them into a file and keep it private (`chmod 600`):

```bash
# llm.env
LLM_BASE_URL=https://api.openai.com/v1
LLM_API_KEY=sk-...
LLM_MODEL=gpt-4.1-mini
# parallel requests, optional
LLM_CONCURRENCY=4
# requests per minute, optional
LLM_RPM=60
```

The same variables can come from the environment; `OPENAI_BASE_URL` / `OPENAI_API_KEY`
are used as fallbacks. Command-line flags `--llm-base-url`, `--llm-api-key`, `--llm-model`
override everything, but avoid passing keys on the command line: they are visible in `ps`
and saved in shell history.

Any model that can follow instructions and return JSON works. Reasoning ("thinking") models
are fine too: if an answer is cut off, the token budget is doubled automatically.

## Usage

```bash
yt-chapters "https://www.youtube.com/watch?v=CHBBCEOl-UE" --env-file llm.env
yt-chapters ./recording.mp3 --env-file llm.env        # local audio or video file
yt-chapters URL --env-file llm.env --limit-minutes 15  # quick test on the first 15 minutes
yt-chapters URL --env-file llm.env --json            # also topics.json
yt-chapters URL --until asr                            # transcript only, no LLM needed
yt-chapters URL --env-file llm.env --debug             # keep all intermediate files
yt-chapters URL --env-file llm.env --debug --from topics  # then redo topics only
```

Results go to `./<video id>/topics.md` (or `./<file name>/`, or `--out DIR`).

Main options (`yt-chapters --help` lists all):

| Option | Default | Meaning |
|---|---|---|
| `--json` | | also keep `topics.json` |
| `--ssh-proxy HOST` | | download through an SSH server you can log in to (`ssh -D` for the run): a host from `~/.ssh/config` or `"user@host -p PORT -i KEY"` [`YT_SSH_PROXY`] |
| `--cookies-from-browser BROWSER` | | use the YouTube login of your browser (`firefox`, `chrome`, `firefox:/path/to/profile`), only when YouTube refuses to serve the video without signing in [`YT_COOKIES_FROM_BROWSER`] |
| `--proxy URL` | | proxy for yt-dlp, e.g. `socks5h://127.0.0.1:1080` [`YT_PROXY`] |
| `--debug` | | keep all intermediate files and LLM logs |
| `--from STAGE`, `--until STAGE` | | force a stage and everything after it / stop after a stage (intermediate files are then kept) |
| `--concurrency N` | 1 | parallel LLM requests (topic windows and `--text` pieces); 4–8 for cloud APIs, 1 for a local server [`LLM_CONCURRENCY`] |
| `--fallback-env-file FILE` | | a second LLM (same file format as `--env-file`, e.g. a paid API behind a free one): a request goes there after `--fallback-after` (2) API errors or timeouts in a row; after 3 such requests in a row the first LLM is dropped for the rest of the run. Rejected answers do not switch. The second LLM keeps to the `LLM_CONCURRENCY` and `LLM_RPM` of its own file; `--concurrency` and `--rpm` are for the first one [`LLM_FALLBACK_ENV_FILE`] |
| `--rpm N` | | at most N LLM requests per minute, retries included, for APIs with a rate limit (e.g. 40 on a free NVIDIA key); works together with `--concurrency`; 0 switches off the limit set in the file [`LLM_RPM`] |
| `--whole` | | segment the whole transcript in one request, without windows and the merge pass, if it fits the context the server reports in `/v1/models` (else windows as usual); an 8h45m stream is ~135k tokens. Topics come out coarser (about 9 minutes each instead of 3) |
| `--window-minutes`, `--overlap-minutes` | 20, 3 | how the transcript is cut for the LLM |
| `--merge-group` | 30 | entries per merge request |
| `--no-merge` | | skip the merge pass |
| `--no-outline` | | no large parts and no YouTube chapters, just the list of topics |
| `--hide-filler` | | leave ads, donations, greetings and technical breaks out of `topics.md` |
| `--text` | | add the full edited text (see above) |
| `--llm-no-thinking` | | ask a reasoning model (Qwen, GLM and alike) to answer without thinking: several times faster; the quality loss depends on the model |
| `--device` | auto | `cuda` or `cpu` for speech recognition |
| `--asr-batch` | 8 | halved automatically when the GPU runs out of memory |
| `--text-head` | e2e | transcript given to the LLM: punctuated `e2e` or `raw` |
| `--language` | auto | `ru` or `en` to force the recognition language |
| `--md-lang` | auto | language of labels in `topics.md` |

## Performance

Measured on an 8h45m stream:

| Step | Hardware | Time |
|---|---|---|
| speech recognition | RTX 3070 8 GB | ~2 min (~280× real time) |
| speech recognition | 12-core Ryzen CPU, no GPU | ~30 min (~18× real time) |
| topics + merge | local 35B MoE model (llama.cpp, one request at a time) | ~1.5 h |
| topics + merge | cloud API, `--concurrency 4` | minutes |

## Languages

GigaAM-v4 recognizes Russian and English. The prompts are in English and ask the model to
answer in the language of the transcript, so titles come out in the podcast's language.
Other languages are not supported out of the box.

## Known issues

- A download sometimes ends early without an error. The audio length is compared with the
  video's: incomplete audio is downloaded once more, then the run stops before speech
  recognition. Reruns check what was saved earlier in the same way.
- YouTube regularly breaks yt-dlp. If downloading fails, run `install.sh --update`.
- "Sign in to confirm you're not a bot" is about your IP address, not yt-dlp: too many
  downloads from it (behind a provider's NAT, maybe not yours). It usually passes in a few
  hours; until then download through another address with `--ssh-proxy` or `--proxy`, or
  use your browser's login with `--cookies-from-browser firefox`.
- Age-restricted videos need `--cookies-from-browser` and an account with a confirmed age.
  The first attempt is always made without cookies: YouTube may block an account that
  downloads a lot. Do not put the option into the yt-dlp config, there it applies to
  every download.
  Warnings like `n challenge solving failed` do not necessarily mean failure: audio is often
  still downloaded.
- GigaAM has no releases, so it is pinned to a tested commit; its ONNX-related pins are
  relaxed by the installer because yt-chapters does not use ONNX.

## Development

```bash
uv venv --python 3.12 && uv pip install --torch-backend auto -e ".[torch]" pytest ruff
.venv/bin/pytest -q && .venv/bin/ruff check .
```

Tests cover window cutting, stitching, the merge pass (with a fake LLM), parsing and
rendering; they need neither a GPU, nor the network, nor PyTorch.

## Disclaimer

You are responsible for having the right to download and process the content you feed to
this tool, and for following the terms of service of the sites you download from.
Transcripts and summaries are produced automatically and may contain errors.

## Credits and license

- [GigaAM](https://github.com/salute-developers/GigaAM) by SaluteDevices: speech recognition (MIT);
- [yt-dlp](https://github.com/yt-dlp/yt-dlp): downloading (Unlicense).

yt-chapters is released under the [MIT license](LICENSE).
