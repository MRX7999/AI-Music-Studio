# AI Music Studio — MCP Server (`studio_mcp.py`)

Full-control [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) stdio server for **AI Music Studio**. Gives any MCP-capable LLM or agent (Claude Desktop, Claude Code, Cursor, VS Code / Kilo / PerplexiCode, OpenAI Agents, etc.) complete programmatic control over every stage of music production:

**Generate → Edit / Splice / Voice Convert / Split Stems → 3D Stage & Studio Mixing → Preview & Multi-Format Export → Super-Resolution / Reference Mastering / Humanize / AI Detection → Cover & Lyrics → Distributor Package → Telegram / YouTube Publishing & Queue.**

Zero extra dependencies — runs on Python's standard library + the studio's existing engine environment (`requirements-engine.txt`).

---

## Быстрый старт (RU) / Quick Start (EN)

### 0. Установка в 1 клик из приложения или CLI / One-Click Setup (App UI or CLI)

- **В macOS-приложении (`AI Music Studio.app`)**: при первом запуске открывается окно **Контейнер компонентов и MCP** (также всегда доступно по кнопке **`MCP`** в верхней панели, `⇧⌘M`, или в **Настройки → Контейнер и MCP**). Приложение само находит установленные на Mac клиенты (**Claude Desktop**, **Claude Code**, **Cursor**, **Windsurf**, **VS Code**), безопасно дописывает только запись `ai-music-studio` с автоматическим бэкапом `.ams-bak`, создаёт CLI-запускатель `<container>/bin/ai-music-studio-mcp` и проверяет сервер живым тестом `initialize` + `tools/list`.
- **Через CLI / From terminal**:

```bash
# Проверить найденные AI-клиенты и сгенерировать JSON / Inspect clients
python3 -m studio.mcp_installer --project ~/Music/AI\ Music\ Studio --lang ru status

# Установить во все найденные клиенты в 1 клик / Install into all detected clients
python3 -m studio.mcp_installer --project ~/Music/AI\ Music\ Studio --lang ru install

# Или точечно / Or specific clients: claude_desktop, claude_code, cursor, windsurf, vscode
python3 -m studio.mcp_installer install claude_desktop cursor

# Живой самотест по stdio / Live stdio self-test
python3 -m studio.mcp_installer test
```

### 1. Запуск вручную / CLI flags

```bash
python studio_mcp.py \
  --project ~/Music/AI\ Music\ Studio \
  --lang ru
```

Альтернативный запуск модулем / Or as a module:

```bash
python -m studio.mcp_server --project ~/Music/AI\ Music\ Studio --lang en
```

Флаги и переменные окружения / Flags & environment variables:

| CLI Flag | Env Variable | Default | Description |
|---|---|---|---|
| `--project PATH` | `AMS_PROJECT_ROOT` | `~/Music/AI Music Studio` | Working folder for generated songs, `.studio.json` sessions, renders, and `Releases/` |
| `--lang ru\|en` | `AMS_LANG` | `ru` | Language for engine descriptions, labels, and prompts |
| `--acestep-url URL` | `ACESTEP_API_URL` | `http://127.0.0.1:8001` | Local ACE-Step 1.5 server URL |
| `--keychain` | `AMS_LOAD_KEYCHAIN=1` | off (`0`) | Opt-in loading of saved API keys from macOS Keychain |

All third-party service keys (`ACESTEP_API_KEY`, `GPTUNNEL_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`, `SIGHTENGINE_API_USER`, `SIGHTENGINE_API_SECRET`, `ACRCLOUD_TOKEN`, `ACRCLOUD_CONTAINER_ID`, `ACRCLOUD_REGION`) are read from environment variables (or `.env`) and **never** echoed back in tool outputs.

---

### 2. Готовые конфиги клиентов / Ready-to-Paste Client Configs

Replace `/ABS/PATH/TO/AI-Music-Studio` and `/ABS/PATH/TO/.venv/bin/python` with your local paths.

#### Claude Desktop (`~/Library/Application Support/Claude/claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "ai-music-studio": {
      "command": "/ABS/PATH/TO/AI-Music-Studio/.venv/bin/python",
      "args": [
        "/ABS/PATH/TO/AI-Music-Studio/studio_mcp.py",
        "--project", "/Users/YOUR_USER/Music/AI Music Studio",
        "--lang", "ru"
      ],
      "env": {
        "ACESTEP_API_URL": "http://127.0.0.1:8001",
        "AMS_LOAD_KEYCHAIN": "0"
      }
    }
  }
}
```

#### Claude Code (CLI)

```bash
claude mcp add ai-music-studio \
  -e AMS_PROJECT_ROOT="$HOME/Music/AI Music Studio" \
  -e AMS_LANG=ru \
  -- /ABS/PATH/TO/AI-Music-Studio/.venv/bin/python /ABS/PATH/TO/AI-Music-Studio/studio_mcp.py
```

#### Cursor / Windsurf / VS Code / PerplexiCode-Kilo (`.cursor/mcp.json` or `mcp_settings.json`)

```json
{
  "mcpServers": {
    "ai-music-studio": {
      "command": "/ABS/PATH/TO/AI-Music-Studio/.venv/bin/python",
      "args": [
        "/ABS/PATH/TO/AI-Music-Studio/studio_mcp.py",
        "--project", "/Users/YOUR_USER/Music/AI Music Studio",
        "--lang", "ru"
      ],
      "env": {
        "ACESTEP_API_URL": "http://127.0.0.1:8001"
      }
    }
  }
}
```

> To let the MCP server use keys already stored by the macOS app in Keychain, set `"AMS_LOAD_KEYCHAIN": "1"` or pass `"--keychain"`. By default Keychain access is disabled so an agent cannot silently use personal credentials without your explicit opt-in.

---

## Protocol & Architecture Details

- **Wire format**: newline-delimited JSON-RPC 2.0 over `stdin`/`stdout`.
- **Stdout isolation**: on startup `studio/mcp_server.py` duplicates OS file descriptor `1` for JSON-RPC frames and redirects FD `1` to FD `2` (`stderr`) so `print()`, NumPy/librosa warnings, ffmpeg, or ML subprocess banners can never corrupt MCP frames.
- **Supported protocol versions**: `2025-11-25`, `2025-06-18`, `2025-03-26`, `2024-11-05` plus `server/discover` compatibility.
- **Real-time progress & cancellation**:
  - When a client sends `_meta.progressToken`, long-running operations (`music_generate`, `render_final`, `stems_separate`, `audio_humanize`, `release_run_step`, `publish_submit`, etc.) emit `notifications/progress` with `progress`, `total`, and `message`.
  - Sending `notifications/cancelled` with the in-flight `requestId` triggers cooperative cancellation on the worker thread without blocking `ping` or concurrent calls.
- **Structured output**: every tool returns both human-readable JSON `content` and machine-readable `structuredContent`.

---

## Safety Guardrails

1. **Publishing requires explicit confirmation**: `publish_submit` and `publish_queue(action="add")` reject requests unless `confirmed=true`. Setting YouTube visibility to `public` additionally requires `confirm_public=true`.
2. **Cloud AI detection is opt-in only**: `audio_detect_ai` and `release_run_step(step="detect")` default strictly to **local** detectors (`fakeprint`, `aigm`) when `detectors` is omitted. Cloud detectors (`sightengine`, `acrcloud`) only run if explicitly listed. Passing `detectors=[]` skips detection cleanly (`verdict: "skipped"`).
3. **Secrets are never leaked**: `studio_config` reports only the *names* of configured keys (`configured_keys`), never values. `youtube_auth` stores the OAuth `refresh_token` internally in the engine session and omits it from the MCP response.
4. **Opt-in Keychain**: macOS Keychain credentials are only loaded if `--keychain` / `AMS_LOAD_KEYCHAIN=1` is passed or `studio_config(load_keychain=true)` is explicitly called.
5. **Reversible humanize**: `audio_humanize` and `release_run_step(step="humanize")` never double-process `master_humanized.wav` and support `restore=true` to revert cleanly to the pre-humanize master.

---

## Complete Tool Catalog (34 Tools)

### Discovery, Configuration & Library (5)

| Tool | Purpose |
|---|---|
| `studio_info` | List all 10 acoustic scenes, 12 microphone models, preamps, room mic setups, loudness targets, humanize presets, engines, and version |
| `studio_doctor` | Inspect installed Python/ML backends, ffmpeg, external tools, local/cloud AI detectors, and engine availability |
| `studio_config` | Inspect or update `project_root`, `lang`, `acestep_url`, external tool overrides/backends, or trigger opt-in macOS Keychain loading |
| `library_scan` | Scan the project folder for generated tracks, `.studio.json` sessions, and rendered outputs |
| `engine_inspect` | Inspect a generation engine (`demo`, `acestep`, `gptunnel`) — availability, JSON schema of parameters, models, and cost estimate |

### Generation, Editing, Voice & Stems (5)

| Tool | Purpose |
|---|---|
| `music_generate` | Generate full songs using `demo`, local `acestep` (ACE-Step 1.5), or cloud `gptunnel` (Suno) |
| `track_edit` | ACE-Step editing modes: `repaint`, `cover`, `extract`, `lego`, `complete` |
| `track_splice` | Splice a regenerated segment back into the original audio with equal-power crossfades (everything outside remains bit-exact) |
| `voice_convert` | Convert vocal timbre via RVC (`mlx-rvc` / configured backend) |
| `stems_separate` | Split any audio track into stems (`hpss` built-in 4-stem or `demucs`) |

### Audio & Spectrum Analysis (2)

| Tool | Purpose |
|---|---|
| `audio_analyze` | Measure integrated LUFS, short-term max, loudness range (LRA), true peak (dBTP), sample peak, duration, sample rate, channels |
| `audio_spectrum` | Detect effective bandwidth / low-pass cutoff (e.g. 16 kHz AI codec roll-off) and frequency band energy |

### 3D Stage, Room & Mixer Session Control (6)

| Tool | Purpose |
|---|---|
| `session_create_or_open` | Open an existing `.studio.json` session or create a new one from an audio file or stem directory (choosing room scene and stem split method) |
| `session_inspect` | Read full session state (room, channels, master bus, export defaults) plus optional live per-channel and master level meters |
| `session_update_room` | Change room preset (`studio_a`, `vocal_booth`, `club`, `concert_hall`, `stadium`, etc.), dimensions, RT60, listener coordinates, mic pair setup, reverb, delay bus, and ambience |
| `session_manage_channels` | Add, remove, duplicate, reorder, or mute/solo channels in a session |
| `session_update_channel` | Edit a musician's 3D stage position `(x, y, z)`, microphone model, distance/angle, preamp drive, gate, 4-band parametric EQ, compressor, stereo width, sends, pan, fader |
| `session_update_master` | Edit master bus EQ, glue/manual compressor, tape/cassette/vinyl color, stereo width, loudness preset/target LUFS, true-peak ceiling, fades, and TPDF dither |

### Rendering & Export (2)

| Tool | Purpose |
|---|---|
| `render_preview` | Render a fast loop preview (any `start_sec` + `duration_sec`) with optional A/B raw mode and per-channel meter readouts |
| `render_final` | Render the full studio master in `wav`, `flac`, `alac`, or `mp3` (with sample rate, bit depth/bitrate, metadata tags, cover art, and optional processed stems) |

### Post-Processing, Mastering, Humanize & AI Check (4)

| Tool | Purpose |
|---|---|
| `audio_superres` | Restore high-frequency bandwidth (`builtin` harmonic exciter, `flashsr`, or `audiosr`) |
| `audio_refmaster` | Match tonal balance and loudness to a reference track (`builtin` or `matchering`) |
| `audio_humanize` | Run the 12-stage humanization DSP (`ultra-low`, `low`, `medium`, `high`, deterministic `seed`, `no_noise` option, 4× true-peak limiter) |
| `audio_detect_ai` | Run AI music detection (defaults to local detectors only; cloud detectors only if explicitly listed; `detectors=[]` skips cleanly) |

### Assets & Full Release Pipeline (6)

| Tool | Purpose |
|---|---|
| `assets_generate` | Generate 3000×3000 cover art (`builtin` or `mflux`/`z-image`) or extract/align synced LRC lyrics (`whisper`) |
| `release_create` | Create a release folder from a master audio track or session |
| `release_list` | List all releases in the project folder with step readiness summary |
| `release_get` | Inspect complete release metadata, file paths, checks, and step readiness |
| `release_update` | Update release metadata (title, artist, album, genre, date, ISRC, UPC, lyrics, AI disclosure, explicit flag, credits) |
| `release_run_step` | Execute any pipeline step: `superres`, `refmaster`, `cover`, `lyrics`, `humanize` (supports `restore=true`), `detect`, `package` (WAV/FLAC/ALAC/MP3 with embedded tags, cover, lyrics) |

### Publishing & Queue (4)

| Tool | Purpose |
|---|---|
| `publish_check` | Validate readiness and credentials for `package`, `telegram`, or `youtube` before publishing |
| `youtube_auth` | Run local loopback OAuth PKCE flow for YouTube Data API v3 (stores refresh token safely in engine config; never returns secret) |
| `publish_submit` | Publish a release to `telegram`, `youtube`, or build `package` (requires `confirmed=true`; YouTube `public` also requires `confirm_public=true`) |
| `publish_queue` | Manage background publish queue: `list`, `add` (requires `confirmed=true`), `cancel`, `retry`, `clear` |

### Isolated App Container & Local ACE-Step Service (3)

| Tool | Purpose |
|---|---|
| `container_status` | Inspect isolated app container directory, disk usage, bundled `uv`, installed components, presets, and local ACE-Step 1.5 service health |
| `container_install` | Install/uninstall components inside the isolated app container (`preset='essential'\|'acestep'\|'full'` or `components=[...]`; `wipe_all=true` requires `confirmed=true`) |
| `acestep_service` | Manage the local ACE-Step 1.5 API server (`status`, `start`, `stop`, `logs`) |

---

## Resources & Resource Templates

| URI | Description |
|---|---|
| `studio://catalog` | Static catalog of scenes, microphones, preamps, loudness presets, humanize presets, and engines |
| `studio://doctor` | Current environment & tool availability report |
| `studio://container` | Isolated app container status, installed components, disk usage, and ACE-Step 1.5 service state |
| `studio://library` | Live scan of the project folder |
| `studio://releases` | All release folders and step statuses |
| `studio://queue` | Current publish queue state |
| `studio://session/{path}` | Live JSON inspection of any `.studio.json` session |
| `studio://release/{id}` | Live JSON inspection of any release folder by ID |

## Guided Prompts

| Prompt | Arguments | Purpose |
|---|---|---|
| `produce_track_end_to_end` | `concept`, `style`, `engine`, `scene` | End-to-end prompt guiding the LLM from generation through 3D mixing, render, mastering, humanize, AI check, and distributor packaging |
| `spatial_mix_and_master` | `session_path`, `target_vibe`, `loudness_target` | Acoustic stage placement, microphone selection, EQ/compression, and loudness normalization workflow |
| `prepare_distributor_release` | `audio_path`, `title`, `artist`, `format` | Release creation, cover/lyrics assets, humanize, local AI check, and tagged distributor package build |
| `audit_and_fix_track` | `audio_path` | Diagnostic workflow: loudness + spectrum cutoff + local AI check → targeted remediation plan |
