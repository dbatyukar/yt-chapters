# Changelog / История изменений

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
