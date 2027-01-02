# Changelog / История изменений

## 0.11.1

- No absurd speeds when a server sends the whole answer at once instead of streaming it:
  the overall speed is shown, and such answers do not count in the averages.
  Больше нет нелепых скоростей, когда сервер отдаёт ответ целиком, а не потоком: показывается
  общая скорость, и в средние такие ответы не входят.

## 0.11.0

- The console shows how fast the LLM gave each answer: tokens, seconds, the
  wait for the first token (the server's queue) and tokens per second after it; the final
  summary has the averages per model.
  В консоли видно, с какой скоростью LLM дала каждый ответ: токены, секунды, ожидание
  первого токена (очередь на сервере) и токены в секунду после него; в итоговой сводке есть
  средние по каждой модели.

## 0.10.0

- `--cookies-from-browser BROWSER` (`YT_COOKIES_FROM_BROWSER`): age-restricted and other
  videos that require signing in. The download is tried without cookies first; they are used
  only after YouTube has asked to sign in. Such errors now get their own hint.
  `--cookies-from-browser BROWSER` (`YT_COOKIES_FROM_BROWSER`): ролики 18+ и другие, для
  которых нужен вход. Сначала скачивание идёт без кук, они подключаются, только если YouTube
  потребовал войти. У таких ошибок теперь своя подсказка.

## 0.9.1

- The length of the downloaded audio is compared with the length of the video. If a part is
  missing, the audio is downloaded once more, then the run stops before speech recognition.
  Reruns, with or without `--from`, check the saved audio and transcript too and start again
  from the download if they are incomplete.
  Длина скачанного звука сверяется с длиной ролика. Если части не хватает, звук скачивается
  ещё раз, а затем прогон останавливается до распознавания. Перезапуски, с `--from` и без,
  проверяют и сохранённые звук и расшифровку и при нехватке начинают заново со скачивания.

## 0.9.0

- `LLM_CONCURRENCY` and `LLM_RPM` in the env file set the limits of that API;
  `--concurrency` and `--rpm` override them. The fallback LLM keeps to the limits of its
  own file.
  `LLM_CONCURRENCY` и `LLM_RPM` в env-файле задают лимиты этого API; `--concurrency` и
  `--rpm` их перекрывают. Резервная LLM соблюдает лимиты из своего файла.

## 0.8.0

- `--whole`: the whole transcript in one request, without windows and the merge pass, when
  it fits the context the server reports in `/v1/models`.
  `--whole`: вся расшифровка одним запросом, без окон и сводки, если помещается в контекст,
  который сервер сообщает в `/v1/models`.
- LLM answers are streamed: `--llm-timeout` now counts silence, not the whole answer, so
  long answers are no longer cut by it or by gateways that drop long silent requests
  (NVIDIA's returns 504 after 5 minutes).
  Ответы LLM идут потоком: `--llm-timeout` считает тишину, а не весь ответ, так что длинные
  ответы больше не обрываются ни им, ни шлюзами, которые рвут долгие молчащие запросы
  (у NVIDIA — 504 через 5 минут).

## 0.7.0

- `--fallback-env-file FILE`: a second LLM for requests the first one fails with API errors
  or timeouts (`--fallback-after N`, default 2); after 3 such requests in a row the first
  one is dropped for the run. The token summary is given per model.
  `--fallback-env-file FILE`: вторая LLM для запросов, на которых первая выдаёт ошибки API
  или тайм-ауты (`--fallback-after N`, по умолчанию 2); после 3 таких запросов подряд
  первая до конца прогона не используется. Итог по токенам выводится по каждой модели.

## 0.6.0

- `--ssh-proxy HOST` downloads through an SSH server (`ssh -D` for the run), `--proxy URL`
  through any proxy; YouTube's "not a bot" check gets its own hint instead of "update yt-dlp".
  `--ssh-proxy HOST` качает через SSH-сервер (`ssh -D` на время прогона), `--proxy URL` —
  через любой прокси; на проверку YouTube «не бот» выводится своя подсказка, а не
  «обновите yt-dlp».
- After a run `meta.json`, `asr.json` and the topic and text caches stay in `.cache`: adding
  `--text` or changing the LLM later needs no new download and no speech recognition.
  YouTube video ids are read from the URL, without asking YouTube.
  После прогона `meta.json`, `asr.json` и кэши тем и текста остаются в `.cache`: добавить
  `--text` или сменить LLM можно без нового скачивания и распознавания. Id ролика YouTube
  берётся из ссылки, без запроса к YouTube.
- The log says when a merge or outline request is sent; with `--debug` every LLM answer
  has its token counts in `llm/*.usage.json`.
  Лог сообщает об отправке запросов слияния и оглавления; с `--debug` у каждого ответа LLM
  есть число токенов в `llm/*.usage.json`.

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
