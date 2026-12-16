# Changelog / История изменений

## 0.5.0

- `--concurrency` now covers `--text` too: pieces are edited in parallel, the text keeps
  its order. `--rpm N` spaces LLM requests to at most N per minute, retries included.
  `--concurrency` теперь действует и на `--text`: куски правятся параллельно, порядок
  текста сохраняется. `--rpm N` растягивает запросы к LLM до N в минуту, с повторами.

## 0.4.1

- At the end of a run the log shows how many LLM requests were made and how many prompt
  and completion tokens they took, as the server reports them.
  В конце прогона лог показывает, сколько было запросов к LLM и сколько токенов они
  заняли на входе и на выходе, по данным сервера.

## 0.4.0

- `--text`: the full text in `topics.md` after the table of contents: the transcript of
  every topic edited by the LLM into readable prose, checked against the transcript;
  failed pieces are retried and finally kept as transcribed.
  `--text`: сам текст в `topics.md` после оглавления: расшифровка каждой темы,
  переписанная LLM в читаемую прозу и сверенная с расшифровкой; неудачные куски
  запрашиваются заново и в крайнем случае остаются как распознаны.
- `--llm-no-thinking`: reasoning models answer without thinking, several times faster.
  `--llm-no-thinking`: рассуждающие модели отвечают без рассуждения, в разы быстрее.

## 0.3.0

- Two-level table of contents in `topics.md`: large parts (about two per hour) with a
  ready-to-paste block of YouTube chapters, topics grouped under them; `--no-outline`.
  Двухуровневое оглавление в `topics.md`: крупные части (примерно две на час) с готовым
  блоком глав для YouTube, темы сгруппированы под ними; `--no-outline`.
- Every topic carries a verbatim quote, checked against the transcript; topics without a
  confirmed quote and Russian summaries with unspoken English words are marked ⚠.
  У каждой темы есть дословная цитата, которая проверяется по расшифровке; темы без
  подтверждённой цитаты и русские пересказы с непроизнесёнными английскими словами
  помечаются ⚠.
- Topics are tagged as ad, donations, greeting or technical; `--hide-filler` leaves them out.
  Темы помечаются как реклама, донаты, приветствия или техническое; `--hide-filler`
  убирает их из файла.
- LLM answers are cached by a fingerprint of model, prompt and transcript: changing any of
  them recomputes exactly what depends on it; the merge pass is cached too.
  Ответы LLM кэшируются по отпечатку модели, промпта и расшифровки: при изменении любого
  из них пересчитывается ровно то, что от него зависит; сводка тоже кэшируется.

## 0.2.0

- By default only `topics.md` is left after a run; `--json` also keeps `topics.json`,
  `--debug` keeps all intermediate files (audio, transcripts, LLM logs). `--keep-wav` is
  replaced by `--debug`.
  По умолчанию после прогона остаётся только `topics.md`; `--json` сохраняет ещё и
  `topics.json`, `--debug` — все промежуточные файлы (аудио, расшифровки, журналы LLM).
  `--keep-wav` заменён на `--debug`.

## 0.1.0

First public release / Первый публичный выпуск.

- YouTube URL (or any site supported by yt-dlp) or a local file → audio only →
  GigaAM-v4 transcript with word timestamps → LLM topic intervals → `topics.md` / `topics.json`.
  Ссылка на YouTube (или любой сайт, который поддерживает yt-dlp) либо локальный файл →
  только аудио → расшифровка GigaAM-v4 с пословными таймкодами → интервалы тем от LLM →
  `topics.md` / `topics.json`.
- Resumable stages, `--from` / `--until`, all intermediate files and LLM logs kept.
  Этапы возобновляются после сбоя, есть `--from` / `--until`, все промежуточные файлы и
  журналы LLM сохраняются.
- Any OpenAI-compatible API; automatic retry with a doubled token budget for truncated answers.
  Любой OpenAI-совместимый API; обрезанный ответ автоматически повторяется с удвоенным
  лимитом токенов.
- GPU out-of-memory fallback (smaller batch), CPU mode.
  При нехватке видеопамяти batch уменьшается; есть режим CPU.
- `install.sh`: isolated environment with the latest dependencies, or reuse of system
  packages; update and uninstall.
  `install.sh`: отдельное окружение со свежими зависимостями или использование системных
  пакетов; обновление и удаление.
