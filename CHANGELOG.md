# Changelog · Изменения

## 1.5.0 — 2026-12-19

Self-contained App Container with one-click component & ACE-Step 1.5 installer, built-in MCP onboarding & client manager in the macOS UI, plus Docker/Compose for Linux/server deployments.

### Added
- **Isolated App Container (`studio/container.py`)**: installs `uv` (official Astral GitHub release with SHA-256 checksum verification, zero `curl | sh`), static `ffmpeg` (via `imageio-ffmpeg`, no Homebrew required), isolated `uv tool` AI models (`demucs_mlx`/`demucs`, `mlx_whisper`/`whisper`, `mflux`, `aigm`, `mlx_rvc`, `audiosr`), isolated `matchering` GPLv3 venv, and a managed **ACE-Step 1.5** checkout + background API server (`AceStepService` with Apple Silicon MLX env vars and clean shutdown on app exit) inside `~/Library/Application Support/AI Music Studio/container` (macOS) or `~/.local/share/ai-music-studio/container` (Linux). Presets: `essential`, `acestep`, `full`.
- **In-app MCP & Container onboarding and management (`ContainerMCPView.swift`, `studio/mcp_installer.py`)**:
  - Automatically offers setup on first launch (dismissible with *"Don't show automatically on launch"*, skipped during `--selftest`/`--smoke`/`--screenshots`), and stays one click away via the top-bar **`MCP`** button (`⇧⌘M`), `EngineMenu`, and **Settings → Container & MCP**.
  - Auto-detects **Claude Desktop**, **Claude Code**, **Cursor**, **Windsurf**, and **VS Code**, installs/updates/removes only the `ai-music-studio` entry atomically with `.ams-bak` backups, writes a standalone CLI shim `<container>/bin/ai-music-studio-mcp`, controls `AMS_LOAD_KEYCHAIN`, and runs a live stdio self-test (`initialize` + `tools/list`).
  - **Generate** tab now offers active **Install & Start ACE-Step 1.5** / **Start ACE-Step Server** buttons with inline progress and cancellation right inside the engine hint banner; **Settings → AI Models** adds per-tool **Install / Remove** buttons.
- **3 new MCP tools + 1 resource** (now **37 tools**, **6 static resources**, **2 templates**, **4 prompts**): `container_status`, `container_install` (with `confirmed=True` gate for `wipe_all`), `acestep_service`, and `studio://container`.
- **Docker / Compose & CLI bootstrapper**: `Dockerfile`, `docker-compose.yml`, `.dockerignore`, `scripts/install_container.sh`, and [`docs/CONTAINER.md`](docs/CONTAINER.md).
- `macos/build_app.sh` now bundles `studio_mcp.py` inside `Contents/Resources/engine/` and `SelfTest.swift` checks `container.status`, `mcp.status`, and live `mcp.test` during CI.

### Добавлено
- **Изолированный контейнер приложения (`studio/container.py`)**: установка в 1 клик внутри `~/Library/Application Support/AI Music Studio/container` без засорения системы и без Homebrew — скачивает `uv` с проверкой SHA-256, статический `ffmpeg`, AI-инструменты (`demucs_mlx`/`demucs`, `mlx_whisper`/`whisper`, `mflux`, `matchering`, `aigm`, `mlx_rvc`, `audiosr`) и управляемый локальный сервер **ACE-Step 1.5** (с MLX на Apple Silicon и корректной остановкой при закрытии приложения). Пресеты: `essential`, `acestep`, `full`.
- **Мастер первого запуска и управление MCP прямо в macOS-интерфейсе (`ContainerMCPView.swift`, `studio/mcp_installer.py`)**:
  - При первом запуске предлагает установить компоненты контейнера и подключить MCP; всегда доступно по кнопке **`MCP`** в верхней панели (`⇧⌘M`) и во вкладке **Настройки → Контейнер и MCP**.
  - Автоматически находит **Claude Desktop**, **Claude Code**, **Cursor**, **Windsurf** и **VS Code**, безопасно прописывает/обновляет/удаляет только запись `ai-music-studio` с бэкапом `.ams-bak`, управляет доступом к Keychain (`AMS_LOAD_KEYCHAIN`) и запускает живую проверку MCP-сервера по stdio.
  - На вкладке **Генерация** вместо ручной команды терминала появились активные кнопки **«Установить и запустить ACE-Step 1.5»** / **«Запустить сервер ACE-Step»** с прогресс-баром; в **Настройки → AI-модели** добавлены кнопки установки/удаления у каждого инструмента.
- **3 новых MCP-инструмента и ресурс** (итого **37 инструментов**, **6 статических ресурсов**, **2 шаблона**, **4 промпта**): `container_status`, `container_install`, `acestep_service` и `studio://container`.
- **Docker / Docker Compose и CLI-установщик**: `Dockerfile`, `docker-compose.yml`, `scripts/install_container.sh` и руководство [`docs/CONTAINER.md`](docs/CONTAINER.md).

## 1.4.0 — 2026-12-19

Full MCP server for autonomous AI control of the entire studio workflow, plus six reliability, security, and DSP fixes.

### Added
- **Zero-dependency MCP stdio server** (`studio/mcp_server.py`, `studio_mcp.py`, `python -m studio.mcp_server`) implementing JSON-RPC 2.0 MCP (`2024-11-05`–`2025-11-25` + `server/discover`), stdout FD isolation so DSP/ML logs never corrupt the wire protocol, real-time `notifications/progress`, `notifications/cancelled`, and opt-in macOS Keychain loading (`--keychain` / `AMS_LOAD_KEYCHAIN=1`).
- **34 MCP tools** covering every workflow stage: discovery/config/doctor/library, generation (`demo`, `acestep`, `gptunnel`), editing/splice/voice convert/stem split, audio/spectrum analysis, 3D stage/room/channel/master session editing, preview and final multi-format rendering, super-resolution, reference mastering, humanize (including restore), AI detection, cover/lyrics assets, full release folder lifecycle, YouTube OAuth loopback (with redacted refresh token), and guarded publishing/queue (`confirmed=True`, `confirm_public=True`).
- **5 static MCP resources** (`studio://catalog`, `studio://doctor`, `studio://library`, `studio://releases`, `studio://queue`), **2 resource templates** (`studio://session/{path}`, `studio://release/{id}`), and **4 guided prompts** (`produce_track_end_to_end`, `spatial_mix_and_master`, `prepare_distributor_release`, `audit_and_fix_track`). See [`docs/MCP.md`](docs/MCP.md).

### Fixed
- **AI detection privacy**: `detect.check(..., detectors=None)` now defaults strictly to local detectors only (never implicitly uploading tracks to cloud APIs); explicit `detectors=[]` skips detection cleanly (`verdict="skipped"`) instead of falling back to defaults. `pipeline.run_step`, `engine_server.m_detect_check`, and `ReleaseStore.runAll()` preserve empty lists.
- **Humanize reversibility & atomicity**: re-running humanize always reads the pre-humanize source (never double-processing `master_humanized.wav` or overwriting `meta["humanize"]["input"]`), writes atomically via a temporary file rename, preserves `ready["refmaster"]` in `release.summary()`, and adds `ready["humanize"]`. `tests/test_v13.py` now snapshots bytes immediately after each run to genuinely assert determinism and restore behavior.
- **Dependencies & cover download hardening**: unified `librosa==0.11.0`, upgraded `requests==2.34.2`, `pillow==13.0.0` (Python 3.11+) / `pillow==12.2.0` (Python 3.10), `openai-whisper==20250625`, removed conflicting `audiosr==0.0.7` pin from `requirements-ml.txt` (install via isolated `uv tool install audiosr==0.0.7`), and hardened `download_playlist.get_cover()` with http(s)-only validation, 10 MiB streaming cap, 25 MP pixel limit, and format allowlist (`JPEG`, `PNG`, `WEBP`).
- **YouTube OAuth loopback & upload resilience**: `LoopbackAuth` now ignores `/favicon.ico` and empty probes, preserves the first valid callback, HTML-escapes error parameters with a strict CSP header, and always closes its listening socket in `finally:` on timeout/cancel/completion. `youtube.upload()` wraps the `Content-Range: bytes */size` status probe in `try/except requests.RequestException` so transient drops retry cleanly instead of aborting.
- **Keychain & ACE-Step credential security**: `studio/ui/keystore.py` rejects control characters and whitespace injection before invoking `security -i` and quotes arguments; `AceStepGenerator` strips `Authorization` headers when downloading audio from a cross-origin URL.
- **Humanize DSP peak handling & determinism**: removed module-level `warnings.filterwarnings('ignore')`, replaced the stale-peak double-attenuation and hard `np.clip` path with the 4× oversampled true-peak limiter (`studio.loudness.limiter`), and replaced global `np.random.uniform` TPDF dither with a per-seed `np.random.default_rng(seed + 13)`.

### Добавлено
- **MCP-сервер без внешних зависимостей** (`studio/mcp_server.py`, `studio_mcp.py`, `python -m studio.mcp_server`) поверх stdio JSON-RPC 2.0 с изоляцией `stdout`, стримингом прогресса (`notifications/progress`), отменой долгих задач (`notifications/cancelled`), 34 инструментами на весь цикл от генерации до релиза и публикации, 7 ресурсами и 4 промптами. Подробности и готовые конфиги клиентов — в [`docs/MCP.md`](docs/MCP.md).

### Исправлено
- **Детектор ИИ**: при `detectors=None` запускаются только локальные детекторы (облачные — строго по явному выбору), а пустой список `detectors=[]` честно пропускает шаг (`verdict="skipped"`) в движке, пайплайне и macOS-приложении.
- **Гуманизация в релизе**: повторный запуск всегда берёт исходный мастер до гуманизации, запись идёт атомарно через временный файл, `restore=True` стабильно откатывает изменения после любого числа прогонов, а `summary()` больше не затирает статус `refmaster`.
- **Зависимости и обложки**: обновлены `requests==2.34.2`, `pillow` (`13.0.0` на Python 3.11+ / `12.2.0` на 3.10), `openai-whisper==20250625`, унифицирована `librosa==0.11.0`, убран конфликт `audiosr` из `requirements-ml.txt`, защищён `get_cover()` в `download_playlist.py` (лимит 10 МиБ, 25 МП, проверка формата).
- **YouTube OAuth и загрузка**: loopback-сервер игнорирует `/favicon.ico`, экранирует `error` от XSS, всегда закрывает сокет при отмене/таймауте; status probe при загрузке переживает временный обрыв сети.
- **Секреты**: `keystore.py` блокирует инъекцию управляющих символов в `security -i`; ACE-Step не отправляет `Authorization` при скачивании аудио с чужого origin.
- **DSP гуманизации**: убрано глобальное подавление предупреждений, исправлен баг с двойным ослаблением уровня и жёстким клиппингом (заменён на 4× true-peak лимитер), дизеринг переведён на локальный генератор `default_rng(seed + 13)` для полной воспроизводимости.

## 1.3.0 — 2026-11-04

Your humanize module (humanize.py, in the repo since 1.0.0) is now a step in the release pipeline.

### Added
- Release → Humanize, between Lyrics and the AI check: the 12 production steps of your module (pitch micro-warp, timing jitter, tape saturation, air exciter, organic noise, stereo micro-drift, transient smear, EQ micro-randomize, time-stretch, micro-phase dither, sub-sample timing scatter, micro room reverb).
- Presets ultra-low (default), low, medium, high — exactly as in the module; Seed for repeatability; "Without organic noise" switch. The preset and the "Use in this studio session" switch are remembered.
- The step writes `master_humanized.wav` and it becomes the master for the package and the AI check. `Restore the pre-humanize master` undoes it.
- The module moved to `studio/humanize.py` so the app bundle ships it; `full_pipeline.py` imports it from there (with a fallback for the old location). Requires librosa (`pip install librosa`, added to requirements).

### Notes
- ultra-low keeps the spectrum and timing intact and only changes the signature; medium and high are clearly audible. The step runs once before the AI check; the check itself never changes audio, and the AI disclosure in the publish step stays as it is.

### Добавлено
- «Релиз» → «Гуманизация», между текстом и проверкой на ИИ: 12 шагов обработки из твоего модуля. Пресеты ultra-low (по умолчанию) … high, Seed, переключатель «Без живого шума».
- Шаг пишет `master_humanized.wav`, и он становится мастером для пакета и проверки. Кнопка «Вернуть мастер до гуманизации» отменяет шаг. Нужна библиотека librosa (добавлена в requirements).

## 1.2.3 — 2026-11-04

### Fixed
- AI check → AIGM ensemble failed with "aigm-detector: ensemble_score missing". The pinned aigm-detector (83db9ac) prints `ai_probability`, `model_scores` and `models`; the studio expected `ensemble_score` and `individual_results`. The result is now read from both layouts, also when the CLI prints a list or status lines around the JSON, and a failed run shows the CLI's last line.
- The studio asked for the model `specttra_120s`, which aigm-detector does not have: it skipped it and ran fakeprint alone. The studio now asks for `default` (spectttra-alpha-120s + fakeprint), the ensemble the tool recommends.
- The AI check card shows the score of each model in the AIGM ensemble.

### Исправлено
- «Проверка на ИИ» → ансамбль AIGM падал с ошибкой «aigm-detector: ensemble_score missing»: закреплённая версия aigm-detector выдаёт `ai_probability` и `model_scores`, а студия ждала `ensemble_score`. Теперь читаются оба формата.
- Студия запрашивала несуществующую модель `specttra_120s`, и aigm-detector запускал только fakeprint. Теперь запрашивается `default` — spectttra-alpha-120s + fakeprint.
- В карточке проверки видна оценка каждой модели ансамбля.

## 1.2.2 — 2026-11-04

The distributor package now asks for the format, like Export, and writes the cover, lyrics and release data into the audio file.

### Added
- Release → Distributor package: format WAV, FLAC, ALAC or MP3; sample rate 44.1, 48, 88.2 or 96 kHz (MP3: 44.1 or 48); bit depth 16, 24 or 32-bit float (FLAC and ALAC: 16 or 24) with TPDF dither, or MP3 bitrate 128–320 kbps. The choice is remembered and the publish queue rebuilds the package with it.
- Tags inside the audio file: title, artist, album artist, album, genre, release date and year, composer, lyricist, producer, label, copyright, ISRC, UPC, language (ISO 639-2), explicit flag, track 1/1, the AI note as a comment, plain lyrics and the 3000 px front cover. MP3: ID3v2.3; WAV: LIST INFO plus an ID3v2.3 chunk (read by Finder, Music, foobar2000, Mp3tag); FLAC: Vorbis comments and a PICTURE block; ALAC (M4A): iTunes atoms with the cover and lyrics. "Cover in the file" and "Lyrics in the file" switches.
- Fields for album, release date, composer, lyricist, producer, label, copyright, ISRC, UPC and explicit next to the format; they are saved with the release and go to the tags and `metadata.json`.
- `metadata.json` gains `file`, `format`, `mp3_bitrate_kbps`, `dither` and `embedded_tags`; `checks.json` gains `format` (warns about MP3 and 32-bit float, which distributors often refuse) and `tags`.

### Changed
- `lyrics.txt` holds plain lyrics without `[Verse]`-style tags, with a blank line between sections; it falls back to the LRC lines.
- `package.build`, `release.step` (`package`) and the `package` publish job accept `format`, `sample_rate`, `bit_depth`, `mp3_bitrate`, `dither`, `embed_cover`, `embed_lyrics`. Without options the result is the same WAV 44.1 kHz / 24-bit as before, now with tags.
- ALAC and MP3 need ffmpeg (`brew install ffmpeg`); WAV and FLAC are written without it. No new Python dependencies: the tags are written by `studio/tags.py`.

### Добавлено
- «Релиз» → «Пакет для дистрибьютора»: выбор формата как в экспорте — WAV, FLAC, ALAC или MP3, частота 44,1–96 кГц, разрядность 16/24/32-bit float с дизерингом TPDF или битрейт MP3 128–320 кбит/с. Выбор запоминается, очередь публикации собирает пакет с ним же.
- Теги в самом аудиофайле: название, исполнитель, альбом, жанр, дата, композитор, автор текста, продюсер, лейбл, копирайт, ISRC, UPC, язык, explicit, пометка об ИИ, текст без меток разделов и обложка 3000 px. MP3 — ID3v2.3, WAV — LIST INFO и ID3, FLAC — Vorbis comments и PICTURE, ALAC — атомы iTunes.
- Поля альбома, даты релиза, авторов, лейбла, копирайта, ISRC, UPC и explicit рядом с форматом; сохраняются в релизе.

### Изменено
- `lyrics.txt` — чистый текст без меток `[Куплет]`. ALAC и MP3 требуют ffmpeg, WAV и FLAC — нет. Новых зависимостей Python нет.

## 1.2.1 — 2026-11-04

Fixes for three problems reported on 1.2.0.

### Fixed
- Cover, repaint and the other ACE-Step edits finished on the server, but the studio showed "could not convert string to float: 'N/A'" and the variants were missing from the library. In these modes ACE-Step 1.5 runs without its language model and reports BPM, duration and key as `"N/A"`; the engine now reads them as "unknown" and takes the duration from the audio file. Variants already made with 1.2.0 appear in the library again; their files are not changed. Each variant gets its own seed instead of the whole batch string.
- openai-whisper (and other tools) installed with `pip` into a pyenv version, a venv or a conda environment was not found. The search now covers the engine's own Python, `~/.pyenv/versions/*/bin`, `~/.virtualenvs`, `~/.venv`, miniforge/miniconda/anaconda and python.org framework installs; pyenv shims and scripts whose interpreter was removed are skipped. When the tool selected in Settings is missing, another installed tool for the same job is used and the app shows it (Settings → AI Models, Release → Lyrics). openai-whisper uses a checkpoint already in `~/.cache/whisper` (for example `medium`) instead of downloading `turbo`. A bilingual language field ("en / ru") no longer forces a wrong Whisper language.
- Z-Image Turbo covers failed with an incomplete model: the 5.9 GB model was left half-downloaded, because huggingface_hub cannot continue an interrupted file and starts it over, leaving dead `*.incomplete` files. The app now checks the model offline, downloads it itself before the first cover (mflux's own huggingface_hub, network retries, free-space check, progress in GB with speed and time left, cancel removes its partial files), removes unfinished files of earlier attempts, and then runs mflux offline. Errors say what happened: no connection with how much is downloaded, not enough disk space, not enough memory.

### Changed
- `tools.doctor` reports the search directories, the backend that was asked for and whether a fallback is used, and the model state for mflux and openai-whisper.
- `tools.run` accepts extra environment variables and exact `@progress` lines from the bundled scripts.

### Исправлено
- Кавер, перегенерация фрагмента и другие правки ACE-Step: сервер всё делал, а студия показывала «could not convert string to float: 'N/A'», и варианты не появлялись в библиотеке. Теперь «N/A» читается как «неизвестно», длительность берётся из файла; варианты, сделанные в 1.2.0, снова видны.
- Whisper, установленный через `pip` в pyenv, venv или conda, не находился. Теперь поиск охватывает эти окружения, а если выбранный инструмент не установлен, используется другой установленный для той же задачи. openai-whisper берёт уже скачанную модель (например, `medium`).
- Обложка через Z-Image Turbo не создавалась из-за недокачанной модели. Приложение само докачивает модель с прогрессом, удаляет недокачанные файлы прошлых попыток и запускает mflux офлайн; ошибки объясняют причину.

## 1.2.0 — 2026-11-03

From a generated song to a published release, with local models first. Audio Units hosting is not part of this release.

### Added
- Regenerate part of a song (ACE-Step 1.5 repaint) from the library, a generation result or the open session: region on the waveform or by section, new prompt or lyrics, conservative/balanced/aggressive mode, up to four variants. The result is spliced back with equal-power crossfades and an alignment check, so the audio outside the region stays bit-exact, also for Suno/GPTunneL and imported songs. Cover/restyle, extract, add a track (lego) and complete with the base model. `studio/editing.py`, `edit.run`, `edit.splice`.
- Vocal recording into the session: input device and channel, meter with peak hold and clip warning, headphone monitoring, count-in, backing playback from any position, latency compensation from Core Audio plus a manual offset; takes in `takes/`, added as a vocal channel; optional RVC conversion (mlx-rvc).
- Release page (`⌘5`): release folders with AI disclosure; steps bandwidth restore, cover, lyrics timing, AI check, distributor package; publishing to Telegram and YouTube with a confirmation summary, a queue, retries and a log.
- Spectrum analysis and bandwidth restore to the export rate: FlashSR (MLX, speech-swift) with two-pass window blending, AudioSR 0.0.7, or a built-in harmonic bandwidth extension (no model); the original is kept below the cutoff.
- Cover art: Z-Image Turbo through mflux 0.24.0 (MLX) or built-in generative art; 3000×3000 JPEG and a thumbnail.
- Lyrics timing to LRC/SRT with mlx-whisper 0.4.3 or openai-whisper 20250625, aligned to the user's lyrics.
- AI-generation check: built-in fakeprint detector (MIT weights bundled, NumPy port matching the PyTorch reference), aigm-detector (MLX), Sightengine and ACRCloud with your keys; per-detector scores and a disclosure recommendation.
- Reference mastering as a release step: Matchering 2.0.6 as a separate GPLv3 process, or a built-in matcher (linear-phase EQ toward the reference spectrum with strength and range, BS.1770 loudness match, −1 dBTP limiter).
- Stems through demucs-mlx 1.6.1 or Demucs 4.0.1 as external tools.
- Settings → AI Models (tool status, license, install command, backend per feature, custom path and arguments) and Settings → Publishing (Telegram, YouTube sign-in, Sightengine, ACRCloud; secrets in the Keychain).
- `studio/tools.py` registry and `tools.doctor`; `requirements-mlx.md` with pinned install commands.
- New environment variables in `.env.example` for Telegram, YouTube, Sightengine and ACRCloud.

### Changed
- Engine messages are translated to Russian when the interface is Russian.
- The app bundle copies the bundled model weights and their NOTICE files; `Info.plist` declares microphone use.
- README rebuilt around screenshots and charts generated from real engine output (`scripts/readme_charts.py`); reference tables moved into collapsible sections.
- The Render button no longer wraps in narrow windows; the release page fits the window and the step strip scrolls.

### Добавлено
- Перегенерация части песни (ACE-Step repaint) со склейкой: вне фрагмента звук остаётся бит-в-бит; кавер, извлечение, добавление дорожки, дописывание аранжировки.
- Запись вокала в сессию с мониторингом, отсчётом, фонограммой, компенсацией задержки и обработкой RVC.
- Страница «Релиз»: восстановление спектра, обложка, LRC, проверка на ИИ, пакет для дистрибьютора, публикация в Telegram и на YouTube с подтверждением и очередью.
- Настройки «AI-модели» и «Публикация»; локальные модели через MLX с запасными вариантами.

## 1.1.0 — 2026-10-29

Native macOS studio. The Python engine stays the same project, the interface is now SwiftUI.

### Added
- macOS app in `macos/` (SwiftUI, Swift Package, macOS 14+): Generate, Stage, Mixer and Master pages, a library sidebar, a channel/room inspector, a transport bar with an LCD time display, A/B source switch, output meter and a waveform timeline with the loop region.
- Generate page: engine cards with live status, style tags, lyrics editor with section chips, all common and engine-specific parameters from the engine schema, price estimate for GPTunneL, cancel.
- Stage: plan to scale with draggable musicians and listener, critical distance, room pair, zoom, room size.
- Mixer: channel strips with mic, gain, pan (auto from the stage or manual), reverb and delay sends, mute/solo, faders and meters; master strip with LUFS and true peak.
- Channel inspector: preamp drive, gate, HPF/LPF, four-band parametric EQ with a draggable curve, manual compressor with a transfer curve, width, phase.
- Recording and master: room techniques A-B, X-Y, ORTF, NOS, Blumlein; reverb pre-delay and return; delay bus (time, feedback, high cut, ping-pong); master EQ; manual bus compressor; loudness presets, fades, tail length, dither switch; editable room size, HF/LF decay, early-reflection level and ambience.
- Settings window: language (English/Russian), project folder, preview length, live preview, autosave, monitor volume, stem method; ACE-Step URL/key and GPTunneL key in the macOS Keychain; Python interpreter, engine folder, dependency status, automatic venv setup.
- Undo/redo for every session edit (continuous drags are one step), autosave, keyboard shortcuts.
- `studio/engine_server.py`: JSON-lines engine for the app with progress events, cancellation and background previews; `studio/library.py` (project folder scan) and `studio/i18n.py` (English/Russian engine texts).
- `macos/build_app.sh` builds the `.app` with the engine inside and a zip; `--selftest`, `--screenshots`, `--smoke` and `--project` options; CI job on macOS.
- `requirements-engine.txt`: pinned engine packages without PyQt.
- README in English (`README.md`) and Russian (`README.ru.md`) with screenshots of the new app.

### Changed
- Compressor topology: attack and release now smooth the gain reduction after the static curve (detector → curve → smoothing) instead of smoothing the detector level, so the times behave like the knobs say and no longer depend on how quiet the signal was before a transient. Channel and bus compression on existing sessions can sound slightly different from 1.0.
- Session values are coerced to the field types on load and unknown fields are skipped; sessions from 1.0 open with the new fields at their defaults.
- Scene, microphone and instrument names come from the engine in the interface language; channels that still have their default instrument name follow a language switch, names you typed stay.

## 1.0.0 — 2026-10-29

Первый открытый релиз. Проект `Music_downloader` (загрузка плейлиста, мастеринг AudioSR/Whisper) превращён в AI Music Studio.

### Добавлено
- Вкладка «Генерация»: ACE-Step 1.5 (локальный REST API), Suno через GPTunneL Creative Lab API v2, офлайн демо-синтезатор; форма песни с тегами стиля и структуры, BPM, тональностью, размером, языком, seed, вариантами и параметрами движка; оценка цены для GPTunneL; история результатов.
- Вкладка «Студия»: сцена с перетаскиванием музыкантов, 10 помещений, 12 моделей микрофонов, канальная обработка, микшер с Mute/Solo, превью фрагмента, запись микса и обработанных стемов, отчёт по громкости.
- Движок записи: ранние отражения методом мнимых источников, диффузный хвост с RT60, room-пара A-B, преампы, лента/кассета/винил, bus-компрессор, LUFS по BS.1770-4, true-peak лимитер с 4x оверсэмплингом, дизеринг; экспорт WAV/FLAC/ALAC/MP3 с тегами.
- Разделение готовой песни на дорожки: встроенный HPSS или Demucs.
- Сессии `session.studio.json`, CLI `studio_cli.py` (`generate`, `session`, `render`, `list`).
- Хранение ключа GPTunneL в связке ключей macOS.
- Тесты (37), CI на GitHub Actions, скрипты установки и запуска для macOS.

### Изменено
- `download_playlist.py`: адрес плейлиста и название альбома берутся из `GPTUNNEL_PLAYLIST_URL` / `GPTUNNEL_ALBUM_NAME` или аргументов `--album`, в коде больше нет личных значений по умолчанию.
- `gui_pipeline.py` встроен в приложение как вкладка «Мастеринг» без изменений логики.
