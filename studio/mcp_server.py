"""Model Context Protocol (MCP) server for AI Music Studio.

Gives any MCP-compatible AI model / client (Claude Desktop, Claude Code, Cursor, Windsurf,
VS Code Copilot, Kilo / PerplexiCode, etc.) full end-to-end control over AI Music Studio:
  * Music generation (ACE-Step local, GPTunneL/Suno cloud, instant Demo synth)
  * Timeline editing (repaint, cover, extract, lego, complete, splice) & RVC voice conversion
  * Stem separation (Demucs MLX / PyTorch / HPSS) & audio/spectrum analysis
  * Virtual studio mixing (3D stage acoustics, rooms, mics, channel strips, bus/master, preview & final render)
  * Post-processing (super-resolution, reference mastering, 12-stage humanize, local/cloud AI detection)
  * Release assets (3000x3000 cover art, Whisper-synced LRC/SRT lyrics)
  * Full release pipeline & multi-platform publishing (Distributor package, Telegram, YouTube)

Zero external dependencies beyond AI Music Studio's own Python engine (`requirements-engine.txt`).
Speaks JSON-RPC 2.0 over stdio with strict stdout isolation (FD 1 -> FD 2), real-time progress
notifications, request cancellation, resources, prompts, and protocol negotiation for MCP
2024-11-05 through 2025-11-25 plus 2026-07-28 `server/discover`.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import __version__, humanize as humanize_mod, tools as tools_mod
from .engine_server import SECRET_KEYS, Server as EngineServer, _json_default
from .publish import pipeline as pub_pipeline, release as rel_mod
from .session import Channel, Recording, Session, _coerce

SUPPORTED_PROTOCOL_VERSIONS = (
    "2026-07-28",
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
DEFAULT_PROTOCOL_VERSION = "2025-11-25"

# Keychain account -> env var mapping shared with the macOS app (Keychain service "AI Music Studio")
_MACOS_KEYCHAIN_SERVICES = ("AI Music Studio", "ai-music-studio")
_KEYCHAIN_ACCOUNTS = (
    ("acestep_key", "ACESTEP_API_KEY"),
    ("gptunnel_key", "GPTUNNEL_API_KEY"),
    ("telegram_token", "TELEGRAM_BOT_TOKEN"),
    ("telegram_chat", "TELEGRAM_CHAT_ID"),
    ("youtube_client_id", "YOUTUBE_CLIENT_ID"),
    ("youtube_client_secret", "YOUTUBE_CLIENT_SECRET"),
    ("youtube_refresh", "YOUTUBE_REFRESH_TOKEN"),
    ("sightengine_user", "SIGHTENGINE_API_USER"),
    ("sightengine_secret", "SIGHTENGINE_API_SECRET"),
    ("acrcloud_token", "ACRCLOUD_TOKEN"),
    ("acrcloud_container", "ACRCLOUD_CONTAINER_ID"),
    ("acrcloud_region", "ACRCLOUD_REGION"),
)

SERVER_INSTRUCTIONS = (
    "AI Music Studio MCP server provides full control over music generation, stem separation, "
    "virtual acoustic studio mixing, audio editing, voice conversion, mastering, humanization, "
    "AI detection, asset creation (cover art, synced LRC/SRT lyrics), distributor packaging, and "
    "multi-platform publishing (Telegram, YouTube).\n\n"
    "Recommended workflow:\n"
    "1. Call `studio_info` and `studio_doctor` first to inspect available scenes, mics, engines, and tools.\n"
    "2. Generate a song (`music_generate`) or open an existing track (`session_create_or_open`).\n"
    "3. Inspect geometry (`session_inspect`), adjust room (`session_update_room`), channels "
    "(`session_update_channel`, `session_manage_channels`), and master bus (`session_update_master`).\n"
    "4. Iterate with fast `render_preview` calls checking LUFS, true peak dBTP, and channel meters; "
    "then export with `render_final`.\n"
    "5. Create a release (`release_create`) and run steps (`release_run_step`: superres, refmaster, "
    "cover, lyrics, humanize, detect, package).\n"
    "6. Safety: NEVER pass `confirmed=true` or `confirm_public=true` to `publish_submit` without "
    "explicit approval from the user for the exact target platform, visibility, and release.\n"
    "7. Privacy: `audio_detect_ai` and `detect` step run ONLY local detectors when `detectors` is "
    "omitted and run zero detectors when `detectors=[]`; cloud services (`sightengine`, `acrcloud`) "
    "upload audio only when explicitly requested."
)

_CHANNEL_FIELDS = frozenset(f.name for f in dataclasses.fields(Channel) if f.name != "id")
_RECORDING_FIELDS = frozenset(f.name for f in dataclasses.fields(Recording))
_ROOM_FIELDS = frozenset({
    "name", "scene", "rt60_scale", "ambience_db_offset", "listener_x", "listener_y",
    "room_width", "room_depth", "room_height", "hf_damping", "lf_ratio_scale",
    "early_db_offset", "ambience_kind",
})


class _NullOut:
    """Sink output stream passed to EngineServer so it never writes to MCP stdout."""

    def write(self, _data: str) -> int:
        return len(_data)

    def flush(self) -> None:
        pass


def _default_project_root() -> Path:
    env = os.environ.get("AMS_PROJECT_ROOT") or os.environ.get("AI_MUSIC_STUDIO_ROOT")
    if env:
        return Path(env).expanduser()
    return Path.home() / "Music" / "AI Music Studio"


def _load_macos_keychain_secrets() -> dict[str, str]:
    """Read existing keys from macOS Keychain (read-only) if opted in on Darwin."""
    if sys.platform != "darwin" or shutil.which("security") is None:
        return {}
    found: dict[str, str] = {}
    for account, env_name in _KEYCHAIN_ACCOUNTS:
        if os.environ.get(env_name):
            continue
        for service in _MACOS_KEYCHAIN_SERVICES:
            try:
                r = subprocess.run(
                    ["security", "find-generic-password", "-s", service, "-a", account, "-w"],
                    capture_output=True, text=True, timeout=5,
                )
            except (OSError, subprocess.SubprocessError):
                continue
            if r.returncode == 0 and r.stdout.strip():
                found[env_name] = r.stdout.strip()
                break
    return found


def _save_session_atomic(session: Session, path: Path) -> Path:
    path = Path(path).expanduser()
    if path.suffix.lower() != ".json":
        path = path / "session.studio.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(json.dumps(session.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    return path


def _find_channel(session: Session, selector: str) -> Channel:
    """Resolve channel by id, exact name (case-insensitive), or instrument id."""
    if not selector:
        raise ValueError("channel selector is required")
    ch = session.channel(selector)
    if ch is not None:
        return ch
    low = selector.strip().lower()
    for c in session.channels:
        if c.name.strip().lower() == low:
            return c
    matches = [c for c in session.channels if c.instrument.strip().lower() == low]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        ids = ", ".join(f"{c.id} ({c.name})" for c in matches)
        raise ValueError(f"Multiple channels match instrument '{selector}': {ids}. Specify channel id.")
    avail = ", ".join(f"{c.id}:{c.name}[{c.instrument}]" for c in session.channels) or "none"
    raise KeyError(f"Channel '{selector}' not found. Available channels: {avail}")


def _compact_session(session: Session, path: Path | None = None) -> dict:
    """Concise, LLM-friendly view of a session alongside full parameters."""
    d = session.to_dict()
    return {
        "path": str(path) if path else None,
        "name": session.name,
        "scene": session.scene,
        "channel_count": len(session.channels),
        "channels": [
            {
                "id": c.id, "name": c.name, "instrument": c.instrument, "source": c.source,
                "mic": c.mic, "x": c.x, "y": c.y, "gain_db": c.gain_db, "pan": c.pan,
                "mute": c.mute, "solo": c.solo, "hpf_hz": c.hpf_hz,
                "eq": {"on": c.eq_on, "low_db": c.eq_low_db, "lowmid_db": c.eq_lowmid_db,
                       "mid_db": c.eq_mid_db, "high_db": c.eq_high_db},
                "comp": c.comp, "reverb_send_db": c.reverb_send_db, "delay_send_db": c.delay_send_db,
            }
            for c in session.channels
        ],
        "session": d,
    }


def _annot(*, read_only: bool = False, destructive: bool = False,
           idempotent: bool = False, open_world: bool = False) -> dict:
    return {
        "readOnlyHint": read_only,
        "destructiveHint": destructive,
        "idempotentHint": idempotent,
        "openWorldHint": open_world,
    }


# --------------------------------------------------------------------------- Tool Catalog
# Deterministic order across calls (required for stable LLM prompt caching & MCP 2026-07-28).

TOOL_DEFS: list[dict[str, Any]] = [
    # ── Group 1: Discovery, Environment & Configuration ──────────────────
    {
        "name": "studio_info",
        "description": (
            "Return the complete AI Music Studio catalog: acoustic scenes/rooms, microphones, "
            "polar patterns, instrument presets, preamps, tape emulations, stereo room-mic techniques, "
            "stem separation methods, AI generation engines, humanize presets, output formats, and "
            "default project root."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "lang": {"type": "string", "enum": ["en", "ru"], "description": "Catalog display language."},
            },
        },
        "annotations": _annot(read_only=True, idempotent=True),
    },
    {
        "name": "studio_doctor",
        "description": (
            "Diagnose the local studio environment: installed ML tools (Demucs MLX/PyTorch, "
            "mlx-whisper/openai-whisper, FlashSR/AudioSR, Z-Image Turbo, RVC, aigm-detector), "
            "ffmpeg availability, configured AI detectors, and generation engine availability."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "probe": {
                    "type": "boolean",
                    "description": "When true, run `--version`/`--help` probes on installed CLI tools.",
                },
            },
        },
        "annotations": _annot(read_only=True, idempotent=True),
    },
    {
        "name": "studio_config",
        "description": (
            "Read or update runtime studio configuration: default `project_root`, `lang`, "
            "`acestep_url`, preferred ML `tools`, or load keys from macOS Keychain (`load_keychain`). "
            "Secrets are stored in memory only and NEVER returned in tool output."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_root": {"type": "string", "description": "Default workspace folder for tracks/sessions/releases."},
                "lang": {"type": "string", "enum": ["en", "ru"]},
                "acestep_url": {"type": "string", "description": "ACE-Step REST API base URL (default http://127.0.0.1:8001)."},
                "tools": {
                    "type": "object",
                    "description": "Preferred backend choices, e.g. {'stems': 'demucs_mlx', 'lyrics': 'mlx_whisper', 'superres': 'flashsr'}.",
                },
                "load_keychain": {
                    "type": "boolean",
                    "description": "On macOS, load saved keys from the 'AI Music Studio' Keychain (read-only).",
                },
            },
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=True),
    },
    {
        "name": "library_scan",
        "description": (
            "Scan the project folder (`generated/`, `sessions/`, `renders/`, `releases/`) and list "
            "all generated songs, studio sessions, renders, and release count."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "description": "Project root folder (defaults to configured project_root)."},
            },
        },
        "annotations": _annot(read_only=True, idempotent=True),
    },

    # ── Group 2: AI Music Generation, Timeline Editing & Voice ───────────
    {
        "name": "engine_inspect",
        "description": (
            "Inspect a music generation engine (`demo`, `acestep`, `gptunnel`): check connectivity "
            "(`status`), list models (`models`), fetch engine parameter schema (`schema`), or estimate "
            "cloud generation cost (`price`)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "engine": {"type": "string", "enum": ["demo", "acestep", "gptunnel"], "default": "acestep"},
                "action": {"type": "string", "enum": ["status", "models", "schema", "price"], "default": "status"},
                "request": {
                    "type": "object",
                    "description": "Optional generation request dict used when action='price'.",
                },
            },
            "required": ["engine"],
        },
        "annotations": _annot(read_only=True, idempotent=True, open_world=True),
    },
    {
        "name": "music_generate",
        "description": (
            "Generate one or more music tracks using `demo` (instant offline multi-stem synth), "
            "`acestep` (local ACE-Step 1.5 server), or `gptunnel` (paid Suno/Udio cloud — check "
            "price with `engine_inspect` first!). Saves audio files and JSON sidecars to `<root>/generated/`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "engine": {"type": "string", "enum": ["demo", "acestep", "gptunnel"], "default": "demo"},
                "title": {"type": "string", "description": "Song title."},
                "style": {"type": "string", "description": "Genre, instruments, mood, production tags."},
                "lyrics": {"type": "string", "description": "Structured lyrics with [Verse], [Chorus], etc."},
                "instrumental": {"type": "boolean", "default": False},
                "lang": {"type": "string", "description": "Vocal language code (e.g. 'en', 'ru', 'ja', 'unknown')."},
                "duration": {"type": "number", "description": "Target duration in seconds."},
                "bpm": {"type": "integer", "description": "Tempo in BPM."},
                "key": {"type": "string", "description": "Musical key, e.g. 'A minor', 'C major'."},
                "seed": {"type": "integer", "description": "Random seed for reproducible generation."},
                "variations": {"type": "integer", "minimum": 1, "maximum": 4, "default": 1},
                "model": {"type": "string", "description": "Engine-specific model id."},
                "extra": {"type": "object", "description": "Additional engine-specific parameters."},
                "root": {"type": "string", "description": "Project root folder (defaults to configured project_root)."},
                "out_dir": {"type": "string", "description": "Explicit output directory (overrides <root>/generated)."},
            },
            "required": ["engine"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=False, open_world=True),
    },
    {
        "name": "track_edit",
        "description": (
            "Edit an existing song on the timeline via local ACE-Step 1.5: `repaint` (regenerate time "
            "window [start, end] and optionally crossfade-splice back into the original), `cover` "
            "(re-style keeping melody/structure), `extract` (isolate a specific instrument), `lego` "
            "(add a new instrument track), or `complete` (extend/arrange)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to the source audio file."},
                "task": {"type": "string", "enum": ["repaint", "cover", "extract", "lego", "complete"], "default": "repaint"},
                "start": {"type": "number", "description": "Start time in seconds (for repaint/lego).", "default": 0.0},
                "end": {"type": "number", "description": "End time in seconds (-1 = end of file).", "default": -1.0},
                "prompt": {"type": "string", "description": "Style/arrangement prompt for the edit."},
                "lyrics": {"type": "string", "description": "Lyrics for the edited section or full cover."},
                "track": {"type": "string", "description": "Target instrument name for extract/lego (e.g. 'vocals', 'guitar')."},
                "track_classes": {"type": "array", "items": {"type": "string"}, "description": "Instruments for complete."},
                "strength": {"type": "number", "description": "Cover strength (0..1)."},
                "repaint_mode": {"type": "string", "enum": ["balanced", "aggressive", "conservative"]},
                "repaint_strength": {"type": "number", "description": "Repaint strength (0..1)."},
                "model": {"type": "string", "description": "ACE-Step model (extract/lego/complete require a base model)."},
                "seed": {"type": "integer"},
                "steps": {"type": "integer"},
                "variations": {"type": "integer", "minimum": 1, "maximum": 4, "default": 1},
                "language": {"type": "string"},
                "duration": {"type": "number"},
                "title": {"type": "string"},
                "keep_outside": {"type": "boolean", "default": True, "description": "For repaint, splice edited window back into original."},
                "xfade": {"type": "number", "default": 0.35, "description": "Crossfade duration in seconds when splicing."},
                "root": {"type": "string"},
            },
            "required": ["path"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=False, open_world=True),
    },
    {
        "name": "track_splice",
        "description": (
            "Splice an edited audio clip into an original audio track over [start, end] seconds with "
            "optional cross-correlation phase alignment and smooth crossfades."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "original": {"type": "string", "description": "Path to the original audio file."},
                "edited": {"type": "string", "description": "Path to the edited audio file."},
                "out": {"type": "string", "description": "Destination WAV/FLAC path."},
                "start": {"type": "number", "default": 0.0},
                "end": {"type": "number", "default": -1.0},
                "xfade": {"type": "number", "default": 0.35},
                "align": {"type": "boolean", "default": True},
            },
            "required": ["original", "edited", "out"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=True),
    },
    {
        "name": "voice_convert",
        "description": (
            "Convert the vocal timbre of an audio file (preferably an isolated vocal stem) using a "
            "local RVC `.pth` voice model."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Input vocal audio file."},
                "model": {"type": "string", "description": "Path to the RVC `.pth` model file."},
                "out": {"type": "string", "description": "Output WAV path (optional)."},
                "pitch": {"type": "integer", "default": 0, "description": "Pitch shift in semitones (-12..+12)."},
                "f0": {"type": "string", "default": "rmvpe", "description": "Pitch extraction method (e.g. rmvpe, harvest, crepe)."},
                "index": {"type": "string", "description": "Optional FAISS `.index` file path."},
            },
            "required": ["path", "model"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=False),
    },

    # ── Group 3: Stem Separation & Audio Analysis ────────────────────────
    {
        "name": "stems_separate",
        "description": (
            "Separate a full mix into individual stems (`vocals`, `drums`, `bass`, `guitar`, `piano`, "
            "`other`) using `auto` (prefers Demucs if installed, else built-in HPSS), `demucs`, or `hpss`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to source audio file."},
                "out_dir": {"type": "string", "description": "Output directory for stems (optional)."},
                "method": {"type": "string", "enum": ["auto", "demucs", "hpss"], "default": "auto"},
            },
            "required": ["path"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=True),
    },
    {
        "name": "audio_analyze",
        "description": (
            "Analyze an audio file: duration, sample rate, channel count, integrated LUFS (ITU-R BS.1770-4), "
            "true peak dBTP (4x oversampled), sample peak, RMS/crest dynamic metrics, and waveform overview."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to audio file."},
                "loudness": {"type": "boolean", "default": True, "description": "Compute LUFS and true-peak metrics."},
                "points": {
                    "type": "integer", "minimum": 50, "maximum": 20000, "default": 64,
                    "description": "Number of waveform overview bins (default 64 keeps responses compact for LLMs).",
                },
            },
            "required": ["path"],
        },
        "annotations": _annot(read_only=True, idempotent=True),
    },
    {
        "name": "audio_spectrum",
        "description": (
            "Analyze audio spectral bandwidth / high-frequency cutoff (detects 11 kHz / 16 kHz lossy "
            "roll-off and recommends whether AI super-resolution is helpful). Optionally renders a "
            "spectrogram PNG to `save_image_path`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to audio file."},
                "export_sr": {"type": "integer", "default": 48000, "description": "Target export sample rate in Hz."},
                "save_image_path": {"type": "string", "description": "Optional PNG output path for a spectrogram image."},
                "width": {"type": "integer", "default": 1200},
                "height": {"type": "integer", "default": 360},
            },
            "required": ["path"],
        },
        "annotations": _annot(read_only=True, idempotent=True),
    },

    # ── Group 4: Virtual Studio Mixing, Acoustics & Rendering ────────────
    {
        "name": "session_create_or_open",
        "description": (
            "Open a song into a virtual acoustic studio session (automatically reusing existing stems "
            "or separating stems and assigning mics & stage layout), OR create a new blank/multi-stem "
            "session from explicit `sources`. Saves `session.studio.json` to disk and returns its path."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to a song audio file or sidecar `.json` to open."},
                "sources": {
                    "type": "array", "items": {"type": "string"},
                    "description": "Alternative to `path`: list of stem audio files to build a custom session.",
                },
                "name": {"type": "string", "description": "Session name (for custom sessions)."},
                "scene": {"type": "string", "default": "studio_a", "description": "Acoustic scene id from `studio_info`."},
                "method": {"type": "string", "enum": ["auto", "demucs", "hpss"], "default": "auto"},
                "fresh": {"type": "boolean", "default": False, "description": "Force creating a brand-new session."},
                "force_split": {"type": "boolean", "default": False, "description": "Re-separate stems even if sidecar stems exist."},
                "save_path": {"type": "string", "description": "Explicit `.studio.json` save path (for custom sessions)."},
                "root": {"type": "string"},
            },
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=False),
    },
    {
        "name": "session_inspect",
        "description": (
            "Load a `*.studio.json` session and return its complete mixing state AND calculated 3D "
            "acoustic geometry: room dimensions, RT60, critical distance, listener position, stereo room "
            "mic pair coordinates, and per-channel distance/azimuth/arrival delay/direct-to-reverb ratio."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_path": {"type": "string", "description": "Path to `*.studio.json`."},
            },
            "required": ["session_path"],
        },
        "annotations": _annot(read_only=True, idempotent=True),
    },
    {
        "name": "session_update_room",
        "description": (
            "Modify a session's virtual acoustic space: switch `scene` preset (`studio_a`, `jazz_club`, "
            "`concert_hall`, `cathedral`, `dry`, etc.), resize room (`room_width`, `room_depth`, "
            "`room_height`), tune RT60/damping/early reflections/ambience, move listener (`listener_x`, "
            "`listener_y`), or reset instrument stage layout. Saves atomically to `session_path`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_path": {"type": "string", "description": "Path to `*.studio.json`."},
                "name": {"type": "string"},
                "scene": {"type": "string", "description": "Scene id from `studio_info`."},
                "keep_layout": {"type": "boolean", "default": True, "description": "Preserve stage positions when changing scene."},
                "reset_layout": {"type": "boolean", "default": False, "description": "Reset all channels to scene default stage positions."},
                "room_width": {"type": "number", "description": "Custom room width in meters (1.5..300)."},
                "room_depth": {"type": "number", "description": "Custom room depth in meters (1.5..300)."},
                "room_height": {"type": "number", "description": "Custom room height in meters (1.8..60)."},
                "rt60_scale": {"type": "number", "description": "Multiplier on scene RT60 decay time."},
                "hf_damping": {"type": "number", "description": "High-frequency RT60 multiplier (<1 = darker reverb tail)."},
                "lf_ratio_scale": {"type": "number", "description": "Low-frequency RT60 multiplier."},
                "early_db_offset": {"type": "number", "description": "Early reflections level offset in dB."},
                "ambience_kind": {"type": "string", "enum": ["none", "roomtone", "crowd", "outdoor"]},
                "ambience_db_offset": {"type": "number", "description": "Background ambience level offset in dB."},
                "listener_x": {"type": "number", "description": "Listener X coordinate in meters."},
                "listener_y": {"type": "number", "description": "Listener Y coordinate in meters."},
            },
            "required": ["session_path"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=True),
    },
    {
        "name": "session_manage_channels",
        "description": (
            "Add, remove, duplicate, or apply an instrument preset (`vocals`, `drums`, `bass`, `guitar`, "
            "`piano`, `synth`, `strings`, `brass`, `other`, `mix`, etc.) to channels in a studio session. "
            "Saves atomically to `session_path`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_path": {"type": "string", "description": "Path to `*.studio.json`."},
                "action": {
                    "type": "string",
                    "enum": ["add", "remove", "duplicate", "apply_instrument"],
                },
                "channel": {"type": "string", "description": "Channel id, name, or instrument (for remove/duplicate/apply_instrument)."},
                "source": {"type": "string", "description": "Audio file path (required for action='add')."},
                "name": {"type": "string", "description": "Display name for newly added channel."},
                "instrument": {"type": "string", "description": "Instrument preset id from `studio_info`."},
            },
            "required": ["session_path", "action"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=False),
    },
    {
        "name": "session_update_channel",
        "description": (
            "Patch channel strip parameters on one channel (via `channel` + `params`) or multiple "
            "channels at once (via `updates`). Supports ALL Channel fields: mic, mic_distance_cm, "
            "mic_angle_deg, x, y, gain_db, pan, stereo, width, mute, solo, phase_invert, hpf_hz, "
            "lpf_hz, eq_on, 4-band EQ (eq_low_db/freq, eq_lowmid_db/freq/q, eq_mid_db/freq/q, "
            "eq_high_db/freq), compressor (comp, comp_mode, comp_threshold_db, comp_ratio, "
            "comp_attack_ms, comp_release_ms, comp_knee_db, comp_makeup_db), gate (gate_on, "
            "gate_threshold_db, gate_range_db, gate_release_ms), drive_db, reverb_send_db, "
            "delay_send_db. Saves atomically to `session_path`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_path": {"type": "string", "description": "Path to `*.studio.json`."},
                "channel": {"type": "string", "description": "Single channel selector: id, name, or instrument."},
                "params": {"type": "object", "description": "Channel field updates for `channel`."},
                "updates": {
                    "type": "array",
                    "description": "Batch updates: list of {'channel': '<id|name|instrument>', 'params': {...}}.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "channel": {"type": "string"},
                            "params": {"type": "object"},
                        },
                        "required": ["channel", "params"],
                    },
                },
            },
            "required": ["session_path"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=True),
    },
    {
        "name": "session_update_master",
        "description": (
            "Patch recording, room-mic, reverb/delay return, master EQ, bus compressor, loudness "
            "normalization, and export settings (`recording` dict) and/or session `meta` (title, artist, "
            "album, lyrics, cover). Supports ALL Recording fields: preamp, preamp_drive_db, tape, "
            "room_technique (ab/xy/ortf/nos/blumlein), room_mics_db, pair_spacing_m, room_height_m, "
            "align_room_mics, predelay_ms, reverb_return_db, delay_time_ms, delay_feedback, "
            "delay_hicut_hz, delay_pingpong, delay_return_db, stereo_width, master_eq_on, master_hpf_hz, "
            "master_low_db/freq, master_mid_db/freq/q, master_high_db/freq, bus_comp, bus_comp_mode, "
            "bus_threshold_db, bus_ratio, bus_attack_ms, bus_release_ms, bus_makeup_db, normalize, "
            "target_lufs, ceiling_db, limiter, fade_in_s, fade_out_s, tail_s, dither, sample_rate, "
            "bit_depth, output_format (wav/flac/alac/mp3), mp3_bitrate, seed. Saves atomically."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_path": {"type": "string", "description": "Path to `*.studio.json`."},
                "recording": {"type": "object", "description": "Fields of Session.recording to update."},
                "meta": {"type": "object", "description": "Fields of Session.meta (title, artist, album, lyrics, cover) to merge."},
            },
            "required": ["session_path"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=True),
    },
    {
        "name": "render_preview",
        "description": (
            "Fast studio preview render of a section (`start_s`, `duration_s`) of a `*.studio.json` "
            "session. Returns the preview WAV path plus full loudness (LUFS), true-peak dBTP, headroom, "
            "and per-channel meter report so you can iteratively inspect and refine the mix."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_path": {"type": "string", "description": "Path to `*.studio.json`."},
                "start_s": {"type": "number", "default": 0.0, "description": "Preview start offset in seconds."},
                "duration_s": {"type": "number", "default": 15.0, "description": "Preview length in seconds."},
            },
            "required": ["session_path"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=True),
    },
    {
        "name": "render_final",
        "description": (
            "Render the full studio mixdown of a `*.studio.json` session to `wav`/`flac`/`alac`/`mp3` "
            "using the session's recording/export settings, write a `.report.json`, and optionally "
            "export processed individual stems (`export_stems=true`)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_path": {"type": "string", "description": "Path to `*.studio.json`."},
                "out_path": {"type": "string", "description": "Optional explicit output path (without or with extension)."},
                "export_stems": {"type": "boolean", "default": False, "description": "Also export processed per-channel stems."},
                "start_s": {"type": "number", "default": 0.0},
                "duration_s": {"type": "number", "description": "Optional partial render length in seconds."},
                "root": {"type": "string"},
            },
            "required": ["session_path"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=False),
    },

    # ── Group 5: Standalone Post-Processing, Detection & Assets ──────────
    {
        "name": "audio_superres",
        "description": (
            "Restore missing high frequencies up to 48 kHz on an audio file using FlashSR or AudioSR "
            "(`mode`: 'mid' / 'full' / 'light'; set `force=true` to run even if bandwidth looks full)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "out": {"type": "string", "description": "Output WAV path (optional)."},
                "export_sr": {"type": "integer", "default": 48000},
                "backend": {"type": "string", "description": "Optional explicit backend ('flashsr' or 'audiosr')."},
                "mode": {"type": "string", "default": "mid"},
                "force": {"type": "boolean", "default": False},
                "high_gain_db": {"type": "number", "default": 0.0},
                "steps": {"type": "integer", "default": 12},
                "guidance": {"type": "number", "default": 2.0},
                "two_pass": {"type": "boolean", "default": True},
            },
            "required": ["path"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=True),
    },
    {
        "name": "audio_refmaster",
        "description": (
            "Match tonal EQ balance and loudness of `target` audio to a `reference` track using "
            "builtin spectral matching (or matchering if installed) with true-peak limiting."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Audio track to master."},
                "reference": {"type": "string", "description": "Reference track whose EQ & loudness to match."},
                "out": {"type": "string", "description": "Output WAV path (optional)."},
                "strength": {"type": "number", "default": 1.0, "description": "Match strength 0..1."},
                "max_db": {"type": "number", "default": 6.0, "description": "Max EQ curve swing in dB."},
                "bits": {"type": "integer", "enum": [16, 24, 32], "default": 24},
                "use_limiter": {"type": "boolean", "default": True},
                "backend": {"type": "string"},
            },
            "required": ["target", "reference"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=True),
    },
    {
        "name": "audio_humanize",
        "description": (
            "Run the deterministic 12-stage acoustic humanizer (pitch micro-warp, timing jitter, tape "
            "saturation, air exciter, room/vinyl noise, stereo micro-drift, transient smear, EQ "
            "micro-randomize, phase dither, sub-sample scatter, micro room IR + 4x true-peak limiter) "
            "on an audio file."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Input audio file."},
                "out": {"type": "string", "description": "Output WAV/FLAC path."},
                "preset": {"type": "string", "enum": list(humanize_mod.PRESETS.keys()), "default": "ultra-low"},
                "seed": {"type": "integer", "default": 42, "description": "Deterministic PRNG seed."},
                "skip_noise": {"type": "boolean", "default": False},
                "skip_stretch": {"type": "boolean", "default": True},
            },
            "required": ["path", "out"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=True),
    },
    {
        "name": "audio_detect_ai",
        "description": (
            "Run independent AI-music detectors on an audio file. When `detectors` is omitted, ONLY "
            "available local detectors (`fakeprint`, `aigm`) run — zero cloud uploads. Pass `detectors=[]` "
            "to skip all detectors cleanly. Cloud detectors (`sightengine`, `acrcloud`) upload audio ONLY "
            "when explicitly listed in `detectors`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to audio file."},
                "detectors": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["fakeprint", "aigm", "sightengine", "acrcloud"]},
                    "description": "Explicit detector list. Omit for local-only; [] runs none.",
                },
                "threshold": {"type": "number", "default": 0.5, "minimum": 0.0, "maximum": 1.0},
            },
            "required": ["path"],
        },
        "annotations": _annot(read_only=True, idempotent=True, open_world=True),
    },
    {
        "name": "assets_generate",
        "description": (
            "Generate release assets standalone: `kind='cover'` creates 3000x3000 JPEG cover art "
            "(builtin generative or local Z-Image Turbo diffusion); `kind='lyrics'` aligns lyrics to "
            "audio via Whisper and writes `.lrc`/`.srt`; `kind='parse_lyrics'` parses raw lyrics or LRC."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["cover", "lyrics", "parse_lyrics"]},
                "out": {"type": "string", "description": "Output path (cover base/jpg) or directory (lyrics)."},
                "path": {"type": "string", "description": "Audio path (required for lyrics; optional for builtin cover)."},
                "title": {"type": "string"},
                "artist": {"type": "string"},
                "style": {"type": "string"},
                "mood": {"type": "string"},
                "prompt": {"type": "string", "description": "Explicit visual prompt for cover art."},
                "extra": {"type": "string"},
                "backend": {"type": "string", "description": "Cover backend: 'builtin' or 'zimage'."},
                "seed": {"type": "integer"},
                "lyrics": {"type": "string", "description": "Plain song lyrics text."},
                "lrc": {"type": "string", "description": "LRC text to parse (for kind='parse_lyrics')."},
                "language": {"type": "string", "description": "ISO language hint for Whisper (e.g. 'en', 'ru')."},
            },
            "required": ["kind"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=False),
    },

    # ── Group 6: Full Release Pipeline & Publishing ──────────────────────
    {
        "name": "release_create",
        "description": (
            "Create a new Release workspace under `<root>/releases/` from a finished master audio file "
            "with title, artist, lyrics, and metadata (genre, mood, bpm, key, language, explicit, "
            "isrc, upc, ai disclosure)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "Path to mastered audio file."},
                "title": {"type": "string"},
                "artist": {"type": "string"},
                "lyrics": {"type": "string"},
                "meta": {"type": "object", "description": "Metadata dict (genre, mood, bpm, key, language, explicit, isrc, ai, ...)."},
                "root": {"type": "string"},
            },
            "required": ["source"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=False),
    },
    {
        "name": "release_list",
        "description": "List all releases in the project folder with their ids, titles, and readiness status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string"},
            },
        },
        "annotations": _annot(read_only=True, idempotent=True),
    },
    {
        "name": "release_get",
        "description": (
            "Get full details and step readiness flags (`superres`, `refmaster`, `cover`, `lyrics`, "
            "`humanize`, `detect`, `package`) for a specific release by `id`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Release id."},
                "root": {"type": "string"},
            },
            "required": ["id"],
        },
        "annotations": _annot(read_only=True, idempotent=True),
    },
    {
        "name": "release_update",
        "description": (
            "Update metadata fields (`title`, `artist`, `lyrics_text`, `meta` keys like genre, mood, "
            "description, tags, isrc, explicit, ai disclosure) on an existing release."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Release id."},
                "title": {"type": "string"},
                "artist": {"type": "string"},
                "lyrics_text": {"type": "string"},
                "meta": {"type": "object", "description": "Metadata keys to merge into release.meta."},
                "root": {"type": "string"},
            },
            "required": ["id"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=True),
    },
    {
        "name": "release_run_step",
        "description": (
            "Run one release pipeline step (`step` + `options`) OR a sequential list of steps (`steps`) "
            "on a release. Valid steps: `superres`, `refmaster`, `cover`, `lyrics`, `humanize` "
            "(supports `{'restore': true}` to cleanly revert to pre-humanize master), `detect` "
            "(local-only if `detectors` omitted; `[]` skips all), `package` (builds distributor folder "
            "with tagged audio, cover, lyrics, metadata, and AI check JSON)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Release id."},
                "step": {"type": "string", "enum": list(pub_pipeline.STEPS)},
                "options": {"type": "object", "description": "Step-specific options."},
                "steps": {
                    "type": "array",
                    "description": "Alternative to single `step`: run multiple steps in order.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "step": {"type": "string", "enum": list(pub_pipeline.STEPS)},
                            "options": {"type": "object"},
                        },
                        "required": ["step"],
                    },
                },
                "root": {"type": "string"},
            },
            "required": ["id"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=False, open_world=True),
    },
    {
        "name": "publish_check",
        "description": "Verify credentials and channel/chat connectivity for `telegram` or `youtube` before publishing.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "service": {"type": "string", "enum": ["telegram", "youtube"]},
                "chat_id": {"type": "string", "description": "Optional Telegram chat id/username override."},
            },
            "required": ["service"],
        },
        "annotations": _annot(read_only=True, idempotent=True, open_world=True),
    },
    {
        "name": "youtube_auth",
        "description": (
            "Run YouTube OAuth 2.0 PKCE loopback authorization. Call with `action='start'` to get an "
            "`auth_id` and browser `url` for the user to open; then call `action='wait'` with `auth_id` "
            "to capture tokens into the server session (refresh token is never echoed back to the LLM)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["start", "wait"]},
                "auth_id": {"type": "string", "description": "Returned by action='start' (required for action='wait')."},
                "timeout": {"type": "number", "default": 300, "description": "Seconds to wait for OAuth callback."},
            },
            "required": ["action"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=False, open_world=True),
    },
    {
        "name": "publish_submit",
        "description": (
            "Submit a release to `package` (local distributor bundle), `telegram`, and/or `youtube`. "
            "SAFETY GATE: requires `confirmed=true` (and `confirm_public=true` if YouTube privacy is "
            "'public' without a scheduled `publish_at`). Ask the user for explicit confirmation of the "
            "exact services, title, visibility, and AI disclosure flags before setting `confirmed=true`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Release id."},
                "services": {
                    "type": "object",
                    "description": (
                        "Map of service name ('package', 'telegram', 'youtube') to its options object. "
                        "Example: {'package': {}, 'telegram': {'chat_id': '@mychannel'}, "
                        "'youtube': {'privacy': 'private'}}"
                    ),
                },
                "confirmed": {
                    "type": "boolean", "default": False,
                    "description": "MUST be true after explicit user confirmation.",
                },
                "confirm_public": {
                    "type": "boolean", "default": False,
                    "description": "MUST be true for immediate public YouTube upload.",
                },
                "root": {"type": "string"},
            },
            "required": ["id", "services"],
        },
        "annotations": _annot(read_only=False, destructive=True, idempotent=False, open_world=True),
    },
    {
        "name": "publish_queue",
        "description": (
            "Inspect the publish queue and audit log (`action='list'`), retry failed/waiting jobs "
            "(`action='retry'`), or remove a queued job (`action='remove'`)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "retry", "remove"], "default": "list"},
                "job_id": {"type": "string", "description": "Specific job id (optional for retry, required for remove)."},
                "limit": {"type": "integer", "default": 100, "description": "Max audit log entries for action='list'."},
                "root": {"type": "string"},
            },
            "required": ["action"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=False, open_world=True),
    },

    # ── Group 7: Isolated App Container & Local ACE-Step Service ─────────
    {
        "name": "container_status",
        "description": (
            "Inspect AI Music Studio's isolated application container: directory path, disk usage, "
            "bundled `uv` runtime, installed components (`ffmpeg`, `acestep`, `demucs_mlx`, `demucs`, "
            "`mlx_whisper`, `whisper`, `mflux`, `matchering`, `aigm`, `mlx_rvc`, `audiosr`), available "
            "presets (`essential`, `acestep`, `full`), and managed ACE-Step 1.5 server health."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "probe": {
                    "type": "boolean", "default": False,
                    "description": "Also probe installed tool versions (slightly slower).",
                },
            },
        },
        "annotations": _annot(read_only=True, idempotent=True),
    },
    {
        "name": "container_install",
        "description": (
            "Install or uninstall components inside AI Music Studio's isolated application container "
            "(without touching system Python or Homebrew). Install by `preset` ('essential', 'acestep', "
            "'full') or explicit `components` list. To uninstall, set `action='uninstall'` with "
            "`components` or `wipe_all=true` (SAFETY GATE: `wipe_all=true` requires `confirmed=true` "
            "after explicit user approval)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["install", "uninstall"], "default": "install"},
                "preset": {
                    "type": "string", "enum": ["essential", "acestep", "full"],
                    "description": "Preset bundle for action='install'.",
                },
                "components": {
                    "type": "array", "items": {"type": "string"},
                    "description": "Explicit component IDs (e.g. ['ffmpeg', 'acestep', 'demucs_mlx']).",
                },
                "wipe_all": {
                    "type": "boolean", "default": False,
                    "description": "Remove the entire container directory (only with action='uninstall' and confirmed=true).",
                },
                "confirmed": {
                    "type": "boolean", "default": False,
                    "description": "MUST be true for wipe_all=true after explicit user confirmation.",
                },
            },
        },
        "annotations": _annot(read_only=False, destructive=True, idempotent=False, open_world=True),
    },
    {
        "name": "acestep_service",
        "description": (
            "Manage the local ACE-Step 1.5 API server installed inside the app container: check health "
            "(`action='status'`), start in background and wait until `/health` responds (`action='start'`), "
            "stop the managed process (`action='stop'`), or read recent server logs (`action='logs'`)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["status", "start", "stop", "logs"], "default": "status"},
                "host": {"type": "string", "default": "127.0.0.1"},
                "port": {"type": "integer", "default": 8001},
                "timeout": {"type": "number", "default": 180, "description": "Startup readiness timeout in seconds."},
                "lines": {"type": "integer", "default": 80, "description": "Number of tail log lines for action='logs'."},
            },
            "required": ["action"],
        },
        "annotations": _annot(read_only=False, destructive=False, idempotent=False),
    },
]

# --------------------------------------------------------------------------- Resources & Prompts

STATIC_RESOURCES = [
    {
        "uri": "studio://catalog",
        "name": "Studio Catalog",
        "description": "Scenes, microphones, instruments, preamps, tapes, room techniques, engines, and humanize presets.",
        "mimeType": "application/json",
    },
    {
        "uri": "studio://doctor",
        "name": "Environment Diagnostics",
        "description": "Installed ML backends, ffmpeg status, available detectors, and generation engines.",
        "mimeType": "application/json",
    },
    {
        "uri": "studio://container",
        "name": "Application Container",
        "description": "Isolated app container path, installed components, disk usage, and local ACE-Step 1.5 service status.",
        "mimeType": "application/json",
    },
    {
        "uri": "studio://library",
        "name": "Project Library",
        "description": "Generated tracks, studio sessions, and rendered masters in the active project root.",
        "mimeType": "application/json",
    },
    {
        "uri": "studio://releases",
        "name": "Releases",
        "description": "All release workspaces in the active project root.",
        "mimeType": "application/json",
    },
    {
        "uri": "studio://queue",
        "name": "Publish Queue",
        "description": "Current publishing jobs and recent upload audit log.",
        "mimeType": "application/json",
    },
]

RESOURCE_TEMPLATES = [
    {
        "uriTemplate": "studio://session/{path}",
        "name": "Studio Session",
        "description": "Full parameters and 3D acoustic geometry of a `*.studio.json` file (URL-encoded path).",
        "mimeType": "application/json",
    },
    {
        "uriTemplate": "studio://release/{id}",
        "name": "Release Summary",
        "description": "Metadata, master path, AI check report, and step readiness for a release id.",
        "mimeType": "application/json",
    },
]

PROMPTS = [
    {
        "name": "produce_track_end_to_end",
        "description": "Full end-to-end production: concept -> generation -> stem separation -> virtual studio mix -> final master.",
        "arguments": [
            {"name": "idea", "description": "Musical concept, genre, mood, instruments, vocal style.", "required": True},
            {"name": "engine", "description": "Generation engine: 'acestep', 'gptunnel', or 'demo' (default: 'acestep').", "required": False},
            {"name": "scene", "description": "Virtual room preset (e.g. 'studio_a', 'jazz_club', 'concert_hall').", "required": False},
            {"name": "target_lufs", "description": "Target loudness in LUFS (default: -14).", "required": False},
        ],
    },
    {
        "name": "mix_and_master_session",
        "description": "Analyze, mix, and master an existing song or `*.studio.json` session to broadcast/streaming loudness.",
        "arguments": [
            {"name": "path", "description": "Path to audio track or `*.studio.json` session.", "required": True},
            {"name": "goal", "description": "Desired sound aesthetic (e.g. 'warm intimate jazz', 'punchy modern pop').", "required": False},
            {"name": "target_lufs", "description": "Target LUFS (default: -14).", "required": False},
        ],
    },
    {
        "name": "edit_track_section",
        "description": "Surgically repaint, re-style, extract, or layer a section of an existing track via ACE-Step.",
        "arguments": [
            {"name": "path", "description": "Path to source audio track.", "required": True},
            {"name": "instruction", "description": "What to change and at what timestamps.", "required": True},
        ],
    },
    {
        "name": "prepare_release_package",
        "description": "Prepare a release for distribution: bandwidth check, mastering, cover art, synced lyrics, optional humanize, AI audit, and package.",
        "arguments": [
            {"name": "source", "description": "Path to the mastered audio file.", "required": True},
            {"name": "title", "description": "Release title.", "required": True},
            {"name": "artist", "description": "Artist name.", "required": True},
            {"name": "reference", "description": "Optional reference track path for spectral mastering.", "required": False},
        ],
    },
]


# --------------------------------------------------------------------------- MCP Server

class MCPServer:
    """Thread-safe, zero-dependency MCP JSON-RPC 2.0 server wrapping AI Music Studio."""

    def __init__(
        self,
        out,
        *,
        project_root: Path | str | None = None,
        lang: str | None = None,
        load_keychain: bool = False,
        workers: int = 4,
    ):
        self.out = out
        self.project_root = Path(project_root).expanduser() if project_root else _default_project_root()
        self.engine = EngineServer(out=_NullOut(), lang=lang, workers=workers)
        self.protocol_version = DEFAULT_PROTOCOL_VERSION
        self.log_level = "info"
        self.running = True
        self._write_lock = threading.Lock()
        self._req_lock = threading.Lock()
        self._active: dict[Any, threading.Event] = {}
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ams-mcp")
        if load_keychain:
            self._apply_keychain_secrets()

    def _apply_keychain_secrets(self) -> list[str]:
        found = _load_macos_keychain_secrets()
        loaded = []
        if found.get("ACESTEP_API_KEY") and not self.engine.config.get("acestep_key"):
            self.engine.config["acestep_key"] = found["ACESTEP_API_KEY"]
            loaded.append("ACESTEP_API_KEY")
        if found.get("GPTUNNEL_API_KEY") and not self.engine.config.get("gptunnel_key"):
            self.engine.config["gptunnel_key"] = found["GPTUNNEL_API_KEY"]
            loaded.append("GPTUNNEL_API_KEY")
        for k in SECRET_KEYS:
            if found.get(k) and not self.engine.secrets.get(k):
                self.engine.secrets[k] = found[k]
                loaded.append(k)
        if loaded:
            self.engine._engines.clear()
        return loaded

    def _configured_key_names(self) -> list[str]:
        names = []
        if self.engine.config.get("acestep_key"):
            names.append("ACESTEP_API_KEY")
        if self.engine.config.get("gptunnel_key"):
            names.append("GPTUNNEL_API_KEY")
        for k in SECRET_KEYS:
            if self.engine.secrets.get(k):
                names.append(k)
        return sorted(names)

    def _resolve_root(self, args: dict) -> Path:
        raw = args.get("root")
        return Path(raw).expanduser() if raw else self.project_root

    # ── JSON-RPC transport ────────────────────────────────────
    def send(self, obj: dict) -> None:
        line = json.dumps(obj, ensure_ascii=False, default=_json_default)
        with self._write_lock:
            self.out.write(line + "\n")
            self.out.flush()

    def send_result(self, req_id: Any, result: Any) -> None:
        self.send({"jsonrpc": "2.0", "id": req_id, "result": result})

    def send_error(self, req_id: Any, code: int, message: str, data: Any = None) -> None:
        err: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            err["data"] = data
        self.send({"jsonrpc": "2.0", "id": req_id, "error": err})

    def send_progress(self, token: Any, progress: float, message: str = "") -> None:
        if token is None:
            return
        params: dict[str, Any] = {
            "progressToken": token,
            "progress": round(float(progress), 4),
            "total": 1.0,
        }
        if message:
            params["message"] = str(message)
        self.send({"jsonrpc": "2.0", "method": "notifications/progress", "params": params})

    def _server_meta(self, protocol_version: str) -> dict:
        return {
            "protocolVersion": protocol_version,
            "capabilities": {
                "tools": {"listChanged": False},
                "resources": {"subscribe": False, "listChanged": False},
                "prompts": {"listChanged": False},
                "logging": {},
            },
            "serverInfo": {
                "name": "ai-music-studio",
                "title": "AI Music Studio",
                "version": __version__,
            },
            "instructions": SERVER_INSTRUCTIONS,
        }

    # ── Tool dispatch ─────────────────────────────────────────
    def call_tool(self, name: str, args: dict, *, progress=None, cancel=None) -> Any:
        fn = getattr(self, f"_tool_{name}", None)
        if fn is None:
            raise KeyError(f"Unknown tool: {name}")
        return fn(args or {}, progress=progress, cancel=cancel)

    # Group 1
    def _tool_studio_info(self, a: dict, **_):
        info = self.engine.m_info({"lang": a.get("lang")})
        info["project_root"] = str(self.project_root)
        info["humanize_presets"] = list(humanize_mod.PRESETS.keys())
        info["release_steps"] = list(pub_pipeline.STEPS)
        return info

    def _tool_studio_doctor(self, a: dict, **_):
        doc = self.engine.m_tools_doctor({"probe": bool(a.get("probe"))})
        engines = {}
        for eid in ("demo", "acestep", "gptunnel"):
            try:
                engines[eid] = self.engine.m_engine_status({"engine": eid})
            except Exception as e:  # noqa: BLE001
                engines[eid] = {"ok": False, "detail": str(e)}
        doc["engines"] = engines
        doc["project_root"] = str(self.project_root)
        doc["configured_keys"] = self._configured_key_names()
        return doc

    def _tool_studio_config(self, a: dict, **_):
        if a.get("project_root"):
            self.project_root = Path(a["project_root"]).expanduser()
        cfg_params: dict[str, Any] = {}
        if a.get("lang") in ("en", "ru"):
            cfg_params["lang"] = a["lang"]
        if "acestep_url" in a and a["acestep_url"] is not None:
            cfg_params["acestep_url"] = a["acestep_url"]
        if isinstance(a.get("tools"), dict):
            cfg_params["tools"] = a["tools"]
        if cfg_params:
            self.engine.m_config_set(cfg_params)
        loaded_kc = self._apply_keychain_secrets() if a.get("load_keychain") else []
        return {
            "ok": True,
            "project_root": str(self.project_root),
            "lang": self.engine.lang,
            "acestep_url": self.engine.config.get("acestep_url") or "http://127.0.0.1:8001",
            "tools": {
                "overrides": dict(tools_mod.CONFIG.overrides),
                "backends": dict(tools_mod.CONFIG.backends),
            },
            "configured_keys": self._configured_key_names(),
            "loaded_from_keychain": loaded_kc,
        }

    def _tool_library_scan(self, a: dict, **_):
        root = self._resolve_root(a)
        res = self.engine.m_library_scan({"root": str(root)})
        res["root"] = str(root)
        res["releases"] = rel_mod.list_releases(root)
        return res

    # Group 2
    def _tool_engine_inspect(self, a: dict, **_):
        eng = a.get("engine", "acestep")
        action = a.get("action", "status")
        if action == "status":
            return self.engine.m_engine_status({"engine": eng})
        if action == "models":
            return self.engine.m_engine_models({"engine": eng})
        if action == "schema":
            return self.engine.m_engine_schema({"engine": eng})
        if action == "price":
            return self.engine.m_engine_price({"engine": eng, "request": a.get("request") or {}})
        raise ValueError(f"Unknown action: {action}")

    def _tool_music_generate(self, a: dict, progress=None, cancel=None):
        root = self._resolve_root(a)
        req_fields = ("title", "style", "lyrics", "instrumental", "lang", "duration",
                      "bpm", "key", "seed", "variations", "model", "extra")
        req = {k: a[k] for k in req_fields if k in a and a[k] is not None}
        params: dict[str, Any] = {
            "engine": a.get("engine", "demo"),
            "request": req,
            "root": str(root),
        }
        if a.get("out_dir"):
            params["out_dir"] = a["out_dir"]
        return self.engine.m_generate(params, progress=progress, cancel=cancel)

    def _tool_track_edit(self, a: dict, progress=None, cancel=None):
        params = dict(a)
        params.setdefault("root", str(self._resolve_root(a)))
        return self.engine.m_edit_run(params, progress=progress, cancel=cancel)

    def _tool_track_splice(self, a: dict, **_):
        return self.engine.m_edit_splice(a)

    def _tool_voice_convert(self, a: dict, progress=None, cancel=None):
        return self.engine.m_voice_convert(a, progress=progress, cancel=cancel)

    # Group 3
    def _tool_stems_separate(self, a: dict, progress=None, cancel=None):
        return self.engine.m_stems_separate(a, progress=progress, cancel=cancel)

    def _tool_audio_analyze(self, a: dict, progress=None, cancel=None):
        params = {
            "path": a["path"],
            "loudness": bool(a.get("loudness", True)),
            "points": int(a.get("points", 64)),
        }
        return self.engine.m_analyze(params, progress=progress, cancel=cancel)

    def _tool_audio_spectrum(self, a: dict, **_):
        res = self.engine.m_superres_analyze({
            "path": a["path"],
            "export_sr": int(a.get("export_sr", 48000)),
        })
        if a.get("save_image_path"):
            img = self.engine.m_spectrum_image({
                "path": a["path"],
                "out": a["save_image_path"],
                "width": int(a.get("width", 1200)),
                "height": int(a.get("height", 360)),
            })
            res["spectrogram_path"] = img["path"]
        return res

    # Group 4
    def _tool_session_create_or_open(self, a: dict, progress=None, cancel=None):
        root = self._resolve_root(a)
        if a.get("path"):
            params = {
                "path": a["path"],
                "root": str(root),
                "scene": a.get("scene") or "studio_a",
                "method": a.get("method") or "auto",
                "fresh": bool(a.get("fresh")),
                "force_split": bool(a.get("force_split")),
            }
            res = self.engine.m_session_open_track(params, progress=progress, cancel=cancel)
            sp = Path(res["path"])
            s = Session.load(sp)
            out = _compact_session(s, sp)
            out["created"] = res.get("created", False)
            if res.get("method"):
                out["method"] = res["method"]
            return out
        # Custom session from explicit stem sources or blank
        res = self.engine.m_session_new({
            "name": a.get("name"),
            "scene": a.get("scene") or "studio_a",
            "sources": a.get("sources") or [],
        })
        s = Session.from_dict(res["session"])
        if a.get("save_path"):
            sp = Path(a["save_path"]).expanduser()
        else:
            safe = "".join(c if c.isalnum() or c in " -_()" else "_" for c in s.name).strip() or "session"
            sp = root / "sessions" / safe / "session.studio.json"
        sp = _save_session_atomic(s, sp)
        out = _compact_session(s, sp)
        out["created"] = True
        return out

    def _tool_session_inspect(self, a: dict, **_):
        sp = Path(a["session_path"]).expanduser()
        s = Session.load(sp)
        geom = self.engine.m_session_describe({"session": s.to_dict()})
        out = _compact_session(s, sp)
        out["geometry"] = geom
        return out

    def _tool_session_update_room(self, a: dict, **_):
        sp = Path(a["session_path"]).expanduser()
        s = Session.load(sp)
        if "scene" in a and a["scene"]:
            s.set_scene(str(a["scene"]), keep_layout=bool(a.get("keep_layout", True)))
        if a.get("reset_layout"):
            s.set_scene(s.scene, keep_layout=False)
        if any(k in a for k in ("room_width", "room_depth", "room_height")):
            s.set_room_size(a.get("room_width"), a.get("room_depth"), a.get("room_height"))
        scalar_updates = {k: a[k] for k in a if k in _ROOM_FIELDS and k not in ("scene", "room_width", "room_depth", "room_height")}
        coerced = _coerce(Session, scalar_updates)
        for k, v in coerced.items():
            setattr(s, k, v)
        _save_session_atomic(s, sp)
        out = _compact_session(s, sp)
        out["geometry"] = self.engine.m_session_describe({"session": s.to_dict()})
        return out

    def _tool_session_manage_channels(self, a: dict, **_):
        sp = Path(a["session_path"]).expanduser()
        s = Session.load(sp)
        action = a["action"]
        if action == "add":
            if not a.get("source"):
                raise ValueError("'source' audio file path is required for action='add'")
            res = self.engine.m_session_op({
                "session": s.to_dict(),
                "op": "add_channel",
                "args": {"source": a["source"], "name": a.get("name"), "instrument": a.get("instrument")},
            })
        elif action in ("remove", "duplicate", "apply_instrument"):
            ch = _find_channel(s, a.get("channel", ""))
            if action == "apply_instrument" and not a.get("instrument"):
                raise ValueError("'instrument' preset id is required for action='apply_instrument'")
            op_map = {
                "remove": ("remove_channel", {"channel": ch.id}),
                "duplicate": ("duplicate_channel", {"channel": ch.id}),
                "apply_instrument": ("apply_instrument", {"channel": ch.id, "instrument": a.get("instrument")}),
            }
            op, op_args = op_map[action]
            res = self.engine.m_session_op({"session": s.to_dict(), "op": op, "args": op_args})
        else:
            raise ValueError(f"Unknown channel action: {action}")
        s = Session.from_dict(res["session"], sp.parent)
        _save_session_atomic(s, sp)
        return _compact_session(s, sp)

    def _tool_session_update_channel(self, a: dict, **_):
        sp = Path(a["session_path"]).expanduser()
        s = Session.load(sp)
        batch: list[dict] = []
        if a.get("updates"):
            batch.extend(a["updates"])
        if a.get("channel") is not None:
            batch.append({"channel": a["channel"], "params": a.get("params") or {}})
        if not batch:
            raise ValueError("Provide either ('channel' + 'params') or 'updates'")
        updated_ids = []
        for item in batch:
            ch = _find_channel(s, str(item["channel"]))
            params = item.get("params") or {}
            unknown = sorted(set(params) - _CHANNEL_FIELDS)
            if unknown:
                raise ValueError(
                    f"Unknown Channel field(s): {', '.join(unknown)}. "
                    f"Valid fields: {', '.join(sorted(_CHANNEL_FIELDS))}"
                )
            coerced = _coerce(Channel, params)
            for k, v in coerced.items():
                setattr(ch, k, v)
            updated_ids.append(ch.id)
        _save_session_atomic(s, sp)
        out = _compact_session(s, sp)
        out["updated_channels"] = updated_ids
        return out

    def _tool_session_update_master(self, a: dict, **_):
        sp = Path(a["session_path"]).expanduser()
        s = Session.load(sp)
        rec_patch = a.get("recording") or {}
        if rec_patch:
            unknown = sorted(set(rec_patch) - _RECORDING_FIELDS)
            if unknown:
                raise ValueError(
                    f"Unknown Recording field(s): {', '.join(unknown)}. "
                    f"Valid fields: {', '.join(sorted(_RECORDING_FIELDS))}"
                )
            coerced = _coerce(Recording, rec_patch)
            for k, v in coerced.items():
                setattr(s.recording, k, v)
        meta_patch = a.get("meta")
        if isinstance(meta_patch, dict):
            s.meta.update(meta_patch)
        _save_session_atomic(s, sp)
        return _compact_session(s, sp)

    def _tool_render_preview(self, a: dict, progress=None, cancel=None):
        sp = Path(a["session_path"]).expanduser()
        s = Session.load(sp)
        return self.engine.m_render_preview(
            {
                "session": s.to_dict(),
                "start_s": float(a.get("start_s", 0.0)),
                "duration_s": float(a.get("duration_s", 15.0)),
            },
            progress=progress, cancel=cancel,
        )

    def _tool_render_final(self, a: dict, progress=None, cancel=None):
        sp = Path(a["session_path"]).expanduser()
        s = Session.load(sp)
        params: dict[str, Any] = {
            "session": s.to_dict(),
            "session_path": str(sp),
            "root": str(self._resolve_root(a)),
            "export_stems": bool(a.get("export_stems", False)),
            "start_s": float(a.get("start_s", 0.0)),
        }
        if a.get("out_path"):
            params["out_path"] = a["out_path"]
        if a.get("duration_s") is not None:
            params["duration_s"] = float(a["duration_s"])
        return self.engine.m_render_final(params, progress=progress, cancel=cancel)

    # Group 5
    def _tool_audio_superres(self, a: dict, progress=None, cancel=None):
        return self.engine.m_superres_run(a, progress=progress, cancel=cancel)

    def _tool_audio_refmaster(self, a: dict, progress=None, cancel=None):
        return self.engine.m_refmaster_run(a, progress=progress, cancel=cancel)

    def _tool_audio_humanize(self, a: dict, **_):
        src = Path(a["path"]).expanduser()
        dst = Path(a["out"]).expanduser()
        preset = a.get("preset", "ultra-low")
        if preset not in humanize_mod.PRESETS:
            raise ValueError(f"Unknown preset '{preset}'. Valid: {', '.join(humanize_mod.PRESETS)}")
        seed = int(a.get("seed", 42))
        skip_noise = bool(a.get("skip_noise", False))
        skip_stretch = bool(a.get("skip_stretch", True))
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f".{dst.stem}.{uuid.uuid4().hex[:8]}.tmp{dst.suffix or '.wav'}")
        try:
            humanize_mod.humanize(src, tmp, preset=preset, seed=seed,
                                  skip_noise=skip_noise, skip_stretch=skip_stretch, verbose=False)
            tmp.replace(dst)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
        return {
            "input": str(src), "output": str(dst), "preset": preset, "seed": seed,
            "skip_noise": skip_noise, "skip_stretch": skip_stretch,
        }

    def _tool_audio_detect_ai(self, a: dict, progress=None, cancel=None):
        params: dict[str, Any] = {"path": a["path"], "threshold": float(a.get("threshold", 0.5))}
        if "detectors" in a:
            params["detectors"] = a["detectors"]
        return self.engine.m_detect_check(params, progress=progress, cancel=cancel)

    def _tool_assets_generate(self, a: dict, progress=None, cancel=None):
        kind = a["kind"]
        if kind == "cover":
            if not a.get("out"):
                raise ValueError("'out' path is required for kind='cover'")
            params = {
                "out": a["out"],
                "title": a.get("title", ""),
                "style": a.get("style", ""),
                "mood": a.get("mood", ""),
                "prompt": a.get("prompt", ""),
                "extra": a.get("extra", ""),
                "backend": a.get("backend"),
                "seed": a.get("seed"),
                "audio": a.get("path"),
            }
            return self.engine.m_cover_generate(params, progress=progress, cancel=cancel)
        if kind == "lyrics":
            if not a.get("path"):
                raise ValueError("'path' audio file is required for kind='lyrics'")
            params = {
                "path": a["path"],
                "lyrics": a.get("lyrics", ""),
                "out_dir": a.get("out"),
                "title": a.get("title", ""),
                "artist": a.get("artist", ""),
                "language": a.get("language", ""),
            }
            return self.engine.m_lyrics_build(params, progress=progress, cancel=cancel)
        if kind == "parse_lyrics":
            return self.engine.m_lyrics_parse({"lrc": a.get("lrc", ""), "lyrics": a.get("lyrics", "")})
        raise ValueError(f"Unknown asset kind: {kind}")

    # Group 6
    def _tool_release_create(self, a: dict, **_):
        return self.engine.m_release_create({
            "root": str(self._resolve_root(a)),
            "source": a["source"],
            "title": a.get("title", ""),
            "artist": a.get("artist", ""),
            "lyrics": a.get("lyrics", ""),
            "meta": a.get("meta") or {},
        })

    def _tool_release_list(self, a: dict, **_):
        root = self._resolve_root(a)
        res = self.engine.m_release_list({"root": str(root)})
        res["root"] = str(root)
        return res

    def _tool_release_get(self, a: dict, **_):
        return self.engine.m_release_get({"root": str(self._resolve_root(a)), "id": a["id"]})

    def _tool_release_update(self, a: dict, **_):
        params: dict[str, Any] = {"root": str(self._resolve_root(a)), "id": a["id"]}
        for k in ("title", "artist", "lyrics_text", "meta"):
            if k in a:
                params[k] = a[k]
        return self.engine.m_release_update(params)

    def _tool_release_run_step(self, a: dict, progress=None, cancel=None):
        root = str(self._resolve_root(a))
        rid = a["id"]
        steps_list = a.get("steps")
        if steps_list:
            total = len(steps_list)
            last = None
            ran = []
            for idx, item in enumerate(steps_list):
                st = item["step"]
                opts = item.get("options") or {}

                def step_prog(f, msg="", idx=idx, st=st):
                    if progress:
                        progress((idx + float(f)) / max(total, 1), f"[{st}] {msg}".strip())

                last = self.engine.m_release_step(
                    {"root": root, "id": rid, "step": st, "options": opts},
                    progress=step_prog, cancel=cancel,
                )
                ran.append(st)
            if last is None:
                return self.engine.m_release_get({"root": root, "id": rid})
            last["steps_executed"] = ran
            return last
        if not a.get("step"):
            raise ValueError("Provide either 'step' or 'steps'")
        return self.engine.m_release_step(
            {"root": root, "id": rid, "step": a["step"], "options": a.get("options") or {}},
            progress=progress, cancel=cancel,
        )

    def _tool_publish_check(self, a: dict, **_):
        return self.engine.m_publish_check({"service": a["service"], "chat_id": a.get("chat_id")})

    def _tool_youtube_auth(self, a: dict, progress=None, cancel=None):
        action = a["action"]
        if action == "start":
            return self.engine.m_youtube_auth_start({})
        if action == "wait":
            if not a.get("auth_id"):
                raise ValueError("'auth_id' is required for action='wait'")
            res = self.engine.m_youtube_auth_wait(
                {"auth_id": a["auth_id"], "timeout": float(a.get("timeout", 300))},
                progress=progress, cancel=cancel,
            )
            # SECURITY: keep refresh_token inside self.engine.secrets; never spill it into LLM context!
            return {
                "ok": True,
                "channel": res.get("channel") or {},
                "refresh_token_saved_in_session": bool(res.get("refresh_token")),
                "note": "Refresh token stored in active MCP server session memory (redacted from tool output).",
            }
        raise ValueError(f"Unknown youtube_auth action: {action}")

    def _tool_publish_submit(self, a: dict, progress=None, cancel=None):
        return self.engine.m_publish_submit(
            {
                "root": str(self._resolve_root(a)),
                "id": a["id"],
                "services": a.get("services") or {},
                "confirmed": a.get("confirmed") is True,
                "confirm_public": a.get("confirm_public") is True,
            },
            progress=progress, cancel=cancel,
        )

    def _tool_publish_queue(self, a: dict, progress=None, cancel=None):
        root = str(self._resolve_root(a))
        action = a.get("action", "list")
        if action == "list":
            return self.engine.m_publish_queue({"root": root, "limit": int(a.get("limit", 100))})
        if action == "retry":
            return self.engine.m_publish_retry({"root": root, "job_id": a.get("job_id")},
                                               progress=progress, cancel=cancel)
        if action == "remove":
            if not a.get("job_id"):
                raise ValueError("'job_id' is required for action='remove'")
            return self.engine.m_publish_remove({"root": root, "job_id": a["job_id"]})
        raise ValueError(f"Unknown publish_queue action: {action}")

    def _tool_container_status(self, a: dict, **_):
        return self.engine.m_container_status({"probe": bool(a.get("probe", False))})

    def _tool_container_install(self, a: dict, progress=None, cancel=None):
        action = str(a.get("action") or "install").lower()
        if action == "uninstall":
            return self.engine.m_container_uninstall({
                "components": a.get("components"),
                "wipe_all": bool(a.get("wipe_all", False)),
                "confirmed": a.get("confirmed") is True,
            })
        if action == "install":
            return self.engine.m_container_install(
                {"preset": a.get("preset"), "components": a.get("components")},
                progress=progress,
                cancel=cancel,
            )
        raise ValueError(f"Unknown container_install action: {action}")

    def _tool_acestep_service(self, a: dict, progress=None, cancel=None):
        return self.engine.m_container_acestep(
            {
                "action": a.get("action") or "status",
                "host": a.get("host") or "127.0.0.1",
                "port": int(a.get("port") or 8001),
                "url": a.get("url"),
                "timeout": float(a.get("timeout", 180)),
                "lines": int(a.get("lines", 80)),
            },
            progress=progress,
            cancel=cancel,
        )

    # ── Resources ─────────────────────────────────────────────
    def read_resource(self, uri: str) -> dict:
        if uri == "studio://catalog":
            data = self._tool_studio_info({})
        elif uri == "studio://doctor":
            data = self._tool_studio_doctor({})
        elif uri == "studio://container":
            data = self._tool_container_status({})
        elif uri == "studio://library":
            data = self._tool_library_scan({})
        elif uri == "studio://releases":
            data = self._tool_release_list({})
        elif uri == "studio://queue":
            data = self._tool_publish_queue({"action": "list"})
        elif uri.startswith("studio://session/"):
            raw_path = urllib.parse.unquote(uri[len("studio://session/"):])
            data = self._tool_session_inspect({"session_path": raw_path})
        elif uri.startswith("studio://release/"):
            rid = urllib.parse.unquote(uri[len("studio://release/"):])
            data = self._tool_release_get({"id": rid})
        else:
            raise KeyError(f"Unknown resource URI: {uri}")
        return {
            "contents": [{
                "uri": uri,
                "mimeType": "application/json",
                "text": json.dumps(data, ensure_ascii=False, indent=2, default=_json_default),
            }]
        }

    # ── Prompts ───────────────────────────────────────────────
    def get_prompt(self, name: str, args: dict | None = None) -> dict:
        a = args or {}
        if name == "produce_track_end_to_end":
            idea = a.get("idea", "an atmospheric indie electronic song")
            eng = a.get("engine", "acestep")
            scene = a.get("scene", "studio_a")
            lufs = a.get("target_lufs", "-14")
            text = (
                f"Produce a complete, release-ready track for this idea: {idea}\n\n"
                f"Follow these steps using AI Music Studio MCP tools:\n"
                f"1. Call `studio_info` and `studio_doctor` to verify engines and available acoustic presets.\n"
                f"2. If using paid `gptunnel`, call `engine_inspect(engine='gptunnel', action='price')` first and confirm cost.\n"
                f"3. Generate the track with `music_generate(engine='{eng}', ...)` using well-crafted style tags and lyrics.\n"
                f"4. Open the generated track into a virtual studio with `session_create_or_open(scene='{scene}')`.\n"
                f"5. Inspect `session_inspect`, then shape the 3D stage, mic distances, EQ, compression, and room "
                f"mics via `session_update_room`, `session_update_channel`, and `session_update_master` "
                f"(set `target_lufs={lufs}`, `ceiling_db=-1.0`, `limiter=true`).\n"
                f"6. Run `render_preview`, inspect LUFS / true peak / channel meters, refine the mix if needed, "
                f"and export the final master via `render_final`."
            )
            desc = "End-to-end song generation, virtual studio mixing, and final master export."
        elif name == "mix_and_master_session":
            path = a.get("path", "")
            goal = a.get("goal", "balanced, wide, transparent master")
            lufs = a.get("target_lufs", "-14")
            text = (
                f"Mix and master `{path}` with aesthetic goal: {goal} (target loudness {lufs} LUFS, -1.0 dBTP ceiling).\n\n"
                f"1. Analyze source loudness & spectrum (`audio_analyze`, `audio_spectrum`).\n"
                f"2. If `{path}` is not already a `.studio.json`, call `session_create_or_open(path='{path}')`.\n"
                f"3. Call `session_inspect` to read all channels and room geometry.\n"
                f"4. Adjust room acoustics (`session_update_room`), channel strips (`session_update_channel`), and "
                f"master bus (`session_update_master`).\n"
                f"5. Iterate `render_preview` until LUFS, true peak, and balance match the goal, then run `render_final`."
            )
            desc = "Virtual acoustic studio mixing and mastering workflow."
        elif name == "edit_track_section":
            path = a.get("path", "")
            instr = a.get("instruction", "")
            text = (
                f"Edit `{path}` according to: {instr}\n\n"
                f"1. Inspect the track with `audio_analyze(path='{path}')` to confirm duration.\n"
                f"2. Check `engine_inspect(engine='acestep', action='status')` and `action='models'`.\n"
                f"3. Run `track_edit` with the appropriate task (`repaint`, `cover`, `extract`, `lego`, or `complete`) "
                f"and timestamps. Keep `keep_outside=true` for localized repaints so unaffected regions stay untouched.\n"
                f"4. Verify the edited output with `audio_analyze`."
            )
            desc = "Targeted ACE-Step timeline editing workflow."
        elif name == "prepare_release_package":
            source = a.get("source", "")
            title = a.get("title", "Untitled")
            artist = a.get("artist", "Artist")
            ref = a.get("reference", "")
            ref_line = (
                f"3. Run `refmaster` step with reference `{ref}`.\n"
                if ref else "3. Skip `refmaster` (no reference track specified).\n"
            )
            text = (
                f"Prepare a distributor-ready release for `{source}` — {artist} – {title}.\n\n"
                f"1. Create release via `release_create(source='{source}', title='{title}', artist='{artist}')`.\n"
                f"2. Check bandwidth with `audio_spectrum(path='{source}')`; run `superres` step if high-frequency cutoff is detected.\n"
                f"{ref_line}"
                f"4. Generate 3000x3000 cover art (`cover` step) and synced lyrics (`lyrics` step if lyrics exist).\n"
                f"5. Optionally apply `humanize` step (non-destructive; reversible via `restore: true`).\n"
                f"6. Run local AI audit (`detect` step with omitted `detectors` -> local-only, no cloud upload).\n"
                f"7. Build distributor bundle (`package` step).\n"
                f"8. Summarize the completed package and ASK the user before calling `publish_submit`."
            )
            desc = "Complete release preparation and distributor packaging workflow."
        else:
            raise KeyError(f"Unknown prompt: {name}")
        return {
            "description": desc,
            "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
        }

    # ── JSON-RPC message dispatch ─────────────────────────────
    def _supports_structured_content(self) -> bool:
        return self.protocol_version >= "2025-06-18"

    def handle_message(self, msg: dict) -> None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
            req_id = msg.get("id") if isinstance(msg, dict) else None
            self.send_error(req_id, -32600, "Invalid JSON-RPC 2.0 request")
            return

        method = msg["method"]
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        has_id = "id" in msg and msg["id"] is not None
        req_id = msg.get("id")

        # Notifications (no id -> never respond)
        if not has_id:
            if method == "notifications/cancelled":
                target = params.get("requestId")
                with self._req_lock:
                    ev = self._active.get(target)
                if ev is not None:
                    ev.set()
            elif method in ("notifications/initialized", "notifications/roots/list_changed"):
                pass
            return

        # Fast synchronous protocol methods
        if method == "initialize":
            client_ver = str(params.get("protocolVersion") or "")
            self.protocol_version = (
                client_ver if client_ver in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
            )
            self.send_result(req_id, self._server_meta(self.protocol_version))
            return

        if method == "server/discover":
            self.send_result(req_id, self._server_meta("2026-07-28"))
            return

        if method == "ping":
            self.send_result(req_id, {})
            return

        if method == "logging/setLevel":
            lvl = str(params.get("level") or "info").lower()
            self.log_level = lvl
            self.send_result(req_id, {})
            return

        if method == "tools/list":
            self.send_result(req_id, {"tools": TOOL_DEFS})
            return

        if method == "resources/list":
            self.send_result(req_id, {"resources": STATIC_RESOURCES})
            return

        if method == "resources/templates/list":
            self.send_result(req_id, {"resourceTemplates": RESOURCE_TEMPLATES})
            return

        if method == "prompts/list":
            self.send_result(req_id, {"prompts": PROMPTS})
            return

        if method == "prompts/get":
            try:
                res = self.get_prompt(str(params.get("name") or ""), params.get("arguments"))
                self.send_result(req_id, res)
            except KeyError as e:
                self.send_error(req_id, -32602, str(e))
            return

        # Worker-pooled methods (support cancellation & concurrent ping)
        if method == "resources/read":
            uri = str(params.get("uri") or "")
            self._pool.submit(self._run_resource_read, req_id, uri)
            return

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            if getattr(self, f"_tool_{tool_name}", None) is None:
                self.send_error(req_id, -32602, f"Unknown tool: {tool_name}")
                return
            tool_args = params.get("arguments")
            if tool_args is None:
                tool_args = {}
            if not isinstance(tool_args, dict):
                self.send_error(req_id, -32602, "Tool arguments must be a JSON object")
                return
            meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
            progress_token = meta.get("progressToken")
            ev = threading.Event()
            with self._req_lock:
                self._active[req_id] = ev
            self._pool.submit(self._run_tool_call, req_id, tool_name, tool_args, progress_token, ev)
            return

        self.send_error(req_id, -32601, f"Method not found: {method}")

    def _run_resource_read(self, req_id: Any, uri: str) -> None:
        try:
            self.send_result(req_id, self.read_resource(uri))
        except KeyError as e:
            self.send_error(req_id, -32002, str(e), {"uri": uri})
        except Exception as e:  # noqa: BLE001
            self.send_error(req_id, -32603, f"{type(e).__name__}: {e}")

    def _run_tool_call(
        self, req_id: Any, name: str, args: dict, progress_token: Any, cancel_ev: threading.Event
    ) -> None:
        last_prog = [0.0]

        def progress(frac: float, msg: str = ""):
            if cancel_ev.is_set():
                raise RuntimeError("Cancelled")
            now = time.monotonic()
            if progress_token is not None and (frac >= 1.0 or now - last_prog[0] >= 0.1):
                last_prog[0] = now
                self.send_progress(progress_token, frac, msg)

        try:
            res = self.call_tool(name, args, progress=progress, cancel=cancel_ev.is_set)
            if cancel_ev.is_set():
                raise RuntimeError("Cancelled")
            payload: dict[str, Any] = {
                "content": [{
                    "type": "text",
                    "text": json.dumps(res, ensure_ascii=False, indent=2, default=_json_default),
                }],
                "isError": False,
            }
            if self._supports_structured_content() and isinstance(res, dict):
                # Round-trip through json default so structuredContent is guaranteed pure JSON types
                payload["structuredContent"] = json.loads(
                    json.dumps(res, ensure_ascii=False, default=_json_default)
                )
            self.send_result(req_id, payload)
        except Exception as e:  # noqa: BLE001
            err_obj = {"error": str(e), "type": type(e).__name__, "tool": name}
            self.send_result(req_id, {
                "content": [{
                    "type": "text",
                    "text": json.dumps(err_obj, ensure_ascii=False, indent=2),
                }],
                "isError": True,
            })
        finally:
            with self._req_lock:
                self._active.pop(req_id, None)

    def serve(self, inp) -> None:
        for raw in inp:
            try:
                line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            except UnicodeDecodeError:
                self.send_error(None, -32700, "Parse error: input is not valid UTF-8")
                continue
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError as e:
                self.send_error(None, -32700, f"Parse error: {e}")
                continue
            self.handle_message(msg)
            if not self.running:
                break
        with self._req_lock:
            for ev in self._active.values():
                ev.set()
        try:
            from . import container as _container
            _container.ACESTEP.stop()
        except Exception:
            pass
        self._pool.shutdown(wait=True)
        self.engine.pool.shutdown(wait=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ai-music-studio-mcp",
        description="MCP stdio server giving any AI full control over AI Music Studio.",
    )
    parser.add_argument(
        "--project", "--root", dest="root", default=None,
        help="Default project folder (or set AMS_PROJECT_ROOT).",
    )
    parser.add_argument("--lang", choices=("en", "ru"), default=None, help="Localization language (en/ru).")
    parser.add_argument("--acestep-url", default=None, help="Local ACE-Step 1.5 API URL (or set ACESTEP_API_URL).")
    parser.add_argument(
        "--keychain", action="store_true",
        help="On macOS, read saved keys from 'AI Music Studio' Keychain (or set AMS_LOAD_KEYCHAIN=1).",
    )
    parser.add_argument("--workers", type=int, default=4, help="Max concurrent tool worker threads.")
    args = parser.parse_args(argv)

    # Isolate MCP JSON-RPC stdout: redirect FD 1 -> FD 2 so no library print() can corrupt framing.
    proto_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    proto_out = os.fdopen(proto_fd, "w", buffering=1, encoding="utf-8")

    load_kc = bool(args.keychain or os.environ.get("AMS_LOAD_KEYCHAIN", "").lower() in ("1", "true", "yes"))
    srv = MCPServer(
        proto_out,
        project_root=args.root,
        lang=args.lang,
        load_keychain=load_kc,
        workers=max(1, args.workers),
    )
    if args.acestep_url:
        srv.engine.config["acestep_url"] = args.acestep_url
    try:
        srv.serve(sys.stdin.buffer)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            proto_out.flush()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
