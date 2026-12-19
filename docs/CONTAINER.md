# AI Music Studio — Application Container & Local Services (`studio.container`)

AI Music Studio ships a **dual container architecture** so every user gets one-click component installation with full hardware acceleration:

1. **Native Isolated App Container (macOS Apple Silicon & Linux)** — default inside `AI Music Studio.app` (`~/Library/Application Support/AI Music Studio/container` on macOS, `~/.local/share/ai-music-studio/container` on Linux, override via `AMS_CONTAINER_DIR`).
   - Why native on macOS? Linux Docker containers on macOS cannot access Apple Metal / MLX GPU acceleration. Keeping all runtimes (`uv`, Python 3.11, `ffmpeg`, ACE-Step 1.5, Demucs, Whisper, Z-Image, Matchering, RVC, AI detector) inside one isolated app folder gives **full Metal/MLX speed**, **zero system/Homebrew pollution**, and **one-click removal** without touching your music projects.
2. **Docker / Docker Compose Container (`Dockerfile`, `docker-compose.yml`)** — for Linux servers, VPS, CI, and headless MCP deployments with persistent `/music` and `/container` volumes.

---

## Container Directory Layout

```text
~/Library/Application Support/AI Music Studio/container/
├── bin/                   # uv, uvx, ffmpeg, ai-music-studio-mcp, tool symlinks
├── tools/                 # isolated uv tool environments (Demucs, Whisper, mflux, aigm, rvc, audiosr)
├── python/                # uv-managed Python 3.11 runtime
├── venvs/
│   ├── ffmpeg/            # static ffmpeg via imageio-ffmpeg (no Homebrew needed)
│   └── matchering/        # isolated GPLv3 venv for Matchering 2.0.6
├── services/
│   └── ace-step-1.5/      # ACE-Step 1.5 checkout + uv-synced venv (MLX on Apple Silicon)
├── cache/
│   ├── uv/                # uv package cache
│   └── huggingface/       # HF_HOME for model weights
├── logs/
│   └── acestep.log        # managed ACE-Step 1.5 server log
└── manifest.json
```

Security note: `uv` is downloaded directly from official Astral GitHub release tarballs and verified against its published `.sha256` checksum before extraction — never `curl | sh` and no edits to `~/.zshrc` or system directories.

---

## Presets & Components

| Preset | Components installed |
|---|---|
| `essential` | `ffmpeg`, `demucs_mlx` (Apple Silicon) / `demucs`, `mlx_whisper` / `whisper`, `matchering` |
| `acestep` | `ffmpeg`, `acestep` (ACE-Step 1.5 local song generator & editor) |
| `full` | All components supported on the current machine (`ffmpeg`, `acestep`, `demucs_mlx`/`demucs`, `mlx_whisper`/`whisper`, `mflux`, `matchering`, `aigm`, `mlx_rvc`, `audiosr`) |

---

## Using Inside `AI Music Studio.app` (macOS)

1. On **first launch**, the **App Container & MCP Setup** sheet opens automatically (dismissible with *"Don't show automatically on launch"*).
2. Anytime later, click the **`MCP`** pill button in the top toolbar (`⇧⌘M`) or open **Settings (`⌘,`) → Container & MCP**.
3. On the **Generate** tab, if ACE-Step 1.5 is not running, click **Install & Start ACE-Step 1.5** (or **Start ACE-Step Server**) directly in the banner — the app installs, starts `acestep-api` with Apple Silicon MLX flags (`ACESTEP_LM_BACKEND=mlx`, `TOKENIZERS_PARALLELISM=false`, `ACESTEP_INIT_LLM=auto`), waits for `/health`, and stops it cleanly when you quit the app.
4. To reclaim all disk space, click **Remove Container…** in **Container & MCP** — your `~/Music/AI Music Studio/` projects, sessions, and renders are never touched.

---

## CLI & One-Click Bootstrapper

```bash
# One-click: install essential preset + auto-configure MCP for detected AI clients + self-test
./scripts/install_container.sh

# Install ACE-Step 1.5 (+ ffmpeg) and configure MCP
./scripts/install_container.sh --preset acestep

# Inspect / install / manage ACE-Step directly via Python
python3 -m studio.container status
python3 -m studio.container install --preset essential
python3 -m studio.container install --preset acestep
python3 -m studio.container acestep start
python3 -m studio.container acestep stop
python3 -m studio.container uninstall --wipe-all --yes
```

---

## Docker & Docker Compose (Linux / Server / Headless MCP)

```bash
# Build image
docker compose build

# Install essential AI components into the persistent `ams_container` Docker volume
docker compose --profile tools run --rm bootstrap

# Run the stdio MCP server against your local ./music folder
docker compose run --rm -i mcp

# Optionally start ACE-Step 1.5 API inside Docker on http://127.0.0.1:8001
docker compose --profile acestep up -d
```

---

## MCP Control of Container & ACE-Step

AI assistants connected via MCP can inspect and manage the container directly using:

- `container_status` (and resource `studio://container`)
- `container_install` (`action="install"` with `preset` or `components`; `action="uninstall"` with `wipe_all=True` guarded by `confirmed=True`)
- `acestep_service` (`status`, `start`, `stop`, `logs`)
