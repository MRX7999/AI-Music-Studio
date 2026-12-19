"""Isolated application container for AI Music Studio.

Keeps every runtime binary, virtual environment, local AI tool, ACE-Step 1.5 server,
and Hugging Face model cache inside a single removable directory:

  macOS: ~/Library/Application Support/AI Music Studio/container
  Linux: ~/.local/share/ai-music-studio/container
  Override: AMS_CONTAINER_DIR=/custom/path

Layout:
  <root>/
    bin/                  uv, uvx, ffmpeg, and all UV_TOOL_BIN_DIR entrypoints
    tools/                UV_TOOL_DIR (each AI tool in its own isolated venv)
    python/               UV_PYTHON_INSTALL_DIR (managed standalone Python 3.11)
    venvs/                dedicated isolated venvs (matchering, ffmpeg)
    services/ace-step-1.5 ACE-Step 1.5 checkout + isolated .venv
    cache/uv/             UV_CACHE_DIR
    cache/huggingface/    HF_HOME
    logs/                 acestep.log
    manifest.json         installed component records

Native execution on macOS gives full Apple Silicon Metal / MLX acceleration (which
Linux Docker containers on macOS cannot access) while keeping the host system clean.
Removing the entire container is a single directory wipe.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import queue
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import requests

from . import tools as tools_mod

UV_RELEASE_BASE = "https://github.com/astral-sh/uv/releases/latest/download"
ACESTEP_REPO_URL = "https://github.com/ACE-Step/ACE-Step-1.5.git"
DEFAULT_PYTHON_VERSION = "3.11"


# ── Paths & environment ──────────────────────────────────────────────────────

def container_root() -> Path:
    env = os.environ.get("AMS_CONTAINER_DIR", "").strip()
    if env:
        return Path(os.path.expanduser(env)).resolve()
    if platform.system() == "Darwin":
        return Path.home() / "Library" / "Application Support" / "AI Music Studio" / "container"
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(os.path.expanduser(xdg)) if xdg else (Path.home() / ".local" / "share")
    return base / "ai-music-studio" / "container"


def bin_dir(root: Path | None = None) -> Path:
    return (root or container_root()) / "bin"


def tools_dir(root: Path | None = None) -> Path:
    return (root or container_root()) / "tools"


def python_dir(root: Path | None = None) -> Path:
    return (root or container_root()) / "python"


def venvs_dir(root: Path | None = None) -> Path:
    return (root or container_root()) / "venvs"


def services_dir(root: Path | None = None) -> Path:
    return (root or container_root()) / "services"


def acestep_dir(root: Path | None = None) -> Path:
    return services_dir(root) / "ace-step-1.5"


def cache_dir(root: Path | None = None) -> Path:
    return (root or container_root()) / "cache"


def hf_home(root: Path | None = None) -> Path:
    return cache_dir(root) / "huggingface"


def logs_dir(root: Path | None = None) -> Path:
    return (root or container_root()) / "logs"


def manifest_path(root: Path | None = None) -> Path:
    return (root or container_root()) / "manifest.json"


def ensure_layout(root: Path | None = None) -> Path:
    r = root or container_root()
    for d in (
        r, bin_dir(r), tools_dir(r), python_dir(r), venvs_dir(r),
        services_dir(r), cache_dir(r) / "uv", hf_home(r), logs_dir(r),
    ):
        d.mkdir(parents=True, exist_ok=True)
    return r


def container_env(root: Path | None = None, extra: dict[str, str] | None = None) -> dict[str, str]:
    """Sanitized environment pinned to the isolated container directories."""
    r = root or container_root()
    env = {
        k: v for k, v in os.environ.items()
        if not any(s in k.upper() for s in ("KEY", "TOKEN", "SECRET", "PASSWORD"))
    }
    path_parts = [
        str(bin_dir(r)),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        os.path.expanduser("~/.local/bin"),
        env.get("PATH", ""),
    ]
    env["PATH"] = os.pathsep.join(p for p in path_parts if p)
    env["UV_TOOL_DIR"] = str(tools_dir(r))
    env["UV_TOOL_BIN_DIR"] = str(bin_dir(r))
    env["UV_PYTHON_INSTALL_DIR"] = str(python_dir(r))
    env["UV_CACHE_DIR"] = str(cache_dir(r) / "uv")
    env["HF_HOME"] = str(hf_home(r))
    env["PYTHONUNBUFFERED"] = "1"
    if extra:
        env.update(extra)
    return env


def _load_manifest(root: Path | None = None) -> dict[str, Any]:
    p = manifest_path(root)
    if p.is_file():
        try:
            data = json.loads(p.read_text("utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
    return {"version": 1, "components": {}}


def _save_manifest(data: dict[str, Any], root: Path | None = None) -> None:
    r = ensure_layout(root)
    p = manifest_path(r)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), "utf-8")
    tmp.replace(p)


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for dirpath, _dirnames, filenames in os.walk(path):
        for fn in filenames:
            fp = Path(dirpath) / fn
            try:
                if not fp.is_symlink():
                    total += fp.stat().st_size
            except OSError:
                pass
    return total


# ── Component catalog ────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ComponentSpec:
    id: str
    label: str
    label_ru: str
    group: str                  # runtime / generator / audio / release
    description: str
    description_ru: str
    kind: str                   # uv / ffmpeg / acestep / uv_tool / venv_pkg / brew
    spec: str = ""              # package spec or brew formula
    package_name: str = ""      # uv tool uninstall name
    tool_id: str = ""           # matching studio.tools.TOOLS id (if any)
    apple_silicon_only: bool = False
    size_hint: str = ""


COMPONENTS: list[ComponentSpec] = [
    ComponentSpec(
        "uv", "uv Runtime Manager", "Менеджер окружений uv", "runtime",
        "Standalone uv binary + managed Python 3.11 inside the container (zero system changes).",
        "Изолированный uv + управляемый Python 3.11 внутри контейнера (без изменений системы).",
        kind="uv", size_hint="~45 MB",
    ),
    ComponentSpec(
        "ffmpeg", "FFmpeg (MP3 / ALAC / Video)", "FFmpeg (MP3 / ALAC / видео)", "runtime",
        "Container-isolated static FFmpeg binary for ALAC, MP3, and YouTube video export.",
        "Изолированный бинарник FFmpeg для экспорта ALAC, MP3 и видео для YouTube.",
        kind="ffmpeg", tool_id="ffmpeg", size_hint="~70 MB",
    ),
    ComponentSpec(
        "acestep", "ACE-Step 1.5 Local Server", "Локальный сервер ACE-Step 1.5", "generator",
        "Open-source song generator (MLX on Apple Silicon, PyTorch on CUDA/CPU) managed by the app.",
        "Локальный генератор песен (MLX на Apple Silicon, PyTorch на CUDA/CPU) с запуском из приложения.",
        kind="acestep", size_hint="~3 GB + weights on 1st run",
    ),
    ComponentSpec(
        "demucs_mlx", "Demucs MLX (6-stem separation)", "Demucs MLX (разделение на стемы)", "audio",
        "Fast Apple Silicon stem separator (vocals, drums, bass, guitar, piano, other).",
        "Быстрое разделение на 6 стемов на Apple Silicon.",
        kind="uv_tool", spec="demucs-mlx==1.6.1", package_name="demucs-mlx",
        tool_id="demucs_mlx", apple_silicon_only=True, size_hint="~400 MB",
    ),
    ComponentSpec(
        "demucs", "Demucs PyTorch (stem separation)", "Demucs PyTorch (разделение на стемы)", "audio",
        "Cross-platform PyTorch stem separator (vocals, drums, bass, other).",
        "Кроссплатформенное разделение на стемы через PyTorch.",
        kind="uv_tool", spec="demucs==4.0.1", package_name="demucs",
        tool_id="demucs", size_hint="~1.5 GB",
    ),
    ComponentSpec(
        "mlx_whisper", "Whisper MLX (LRC lyrics timing)", "Whisper MLX (тайминг LRC)", "release",
        "Fast Apple Silicon word-level transcription and LRC alignment.",
        "Быстрое пословное выравнивание LRC-текста на Apple Silicon.",
        kind="uv_tool", spec="mlx-whisper==0.4.3", package_name="mlx-whisper",
        tool_id="mlx_whisper", apple_silicon_only=True, size_hint="~350 MB",
    ),
    ComponentSpec(
        "whisper", "OpenAI Whisper (LRC timing)", "OpenAI Whisper (тайминг LRC)", "release",
        "PyTorch word-level transcription and LRC lyrics alignment.",
        "Пословное выравнивание LRC-текста через PyTorch.",
        kind="uv_tool", spec="openai-whisper==20250625", package_name="openai-whisper",
        tool_id="whisper", size_hint="~1.5 GB",
    ),
    ComponentSpec(
        "matchering", "Matchering 2.0.6 (reference master)", "Matchering 2.0.6 (мастер по референсу)", "audio",
        "GPLv3 reference mastering in its own process-isolated venv.",
        "Мастеринг по референсу (GPLv3) в изолированном venv.",
        kind="venv_pkg", spec="matchering==2.0.6", package_name="matchering",
        tool_id="matchering", size_hint="~180 MB",
    ),
    ComponentSpec(
        "aigm", "AIGM AI-Detector Ensemble", "Ансамбль AI-детекции AIGM", "release",
        "Local SpecTTTra + fakeprint ensemble for AI-music detection.",
        "Локальный ансамбль SpecTTTra + fakeprint для проверки на ИИ.",
        kind="uv_tool",
        spec="aigm-detector[mlx] @ git+https://github.com/shoegazerstella/ai-music-detector@83db9aca8215db53dc539e217414e18ffdb633ad",
        package_name="aigm-detector", tool_id="aigm", size_hint="~600 MB",
    ),
    ComponentSpec(
        "mflux", "mflux / Z-Image Turbo (covers)", "mflux / Z-Image Turbo (обложки)", "release",
        "Local Apple Silicon 3000 px cover art generator (weights download on first run).",
        "Локальная генерация обложек 3000 px на Apple Silicon.",
        kind="uv_tool", spec="mflux==0.24.0", package_name="mflux",
        tool_id="mflux", apple_silicon_only=True, size_hint="~500 MB + weights",
    ),
    ComponentSpec(
        "flashsr", "FlashSR MLX (48 kHz super-res)", "FlashSR MLX (супер-разрешение 48 кГц)", "audio",
        "Fast Apple Silicon 48 kHz bandwidth restoration via Homebrew `speech`.",
        "Быстрое восстановление спектра до 48 кГц на Apple Silicon (через brew speech).",
        kind="brew", spec="speech", package_name="speech",
        tool_id="flashsr", apple_silicon_only=True, size_hint="~150 MB",
    ),
    ComponentSpec(
        "audiosr", "AudioSR 0.0.7 (PyTorch super-res)", "AudioSR 0.0.7 (PyTorch super-res)", "audio",
        "PyTorch bandwidth restoration in its own isolated uv environment.",
        "Восстановление полосы частот (PyTorch) в изолированном окружении uv.",
        kind="uv_tool", spec="audiosr==0.0.7", package_name="audiosr",
        tool_id="audiosr", size_hint="~2.5 GB",
    ),
    ComponentSpec(
        "mlx_rvc", "MLX-RVC (voice conversion)", "MLX-RVC (конвертация голоса)", "audio",
        "Apple Silicon RVC vocal timbre conversion.",
        "Конвертация тембра вокала RVC на Apple Silicon.",
        kind="uv_tool",
        spec="mlx-rvc @ git+https://github.com/lextoumbourou/mlx-rvc@f26633539f1aa935337d8ca5e96c78784698bd7a",
        package_name="mlx-rvc", tool_id="mlx_rvc", apple_silicon_only=True, size_hint="~500 MB",
    ),
]

COMPONENT_MAP: dict[str, ComponentSpec] = {c.id: c for c in COMPONENTS}


def preset_components(preset: str, apple_silicon: bool | None = None) -> list[str]:
    arm_mac = tools_mod.is_apple_silicon() if apple_silicon is None else apple_silicon
    has_brew = shutil.which("brew") is not None
    if preset == "essential":
        if arm_mac:
            return ["uv", "ffmpeg", "demucs_mlx", "mlx_whisper", "matchering"]
        return ["uv", "ffmpeg", "demucs", "whisper", "matchering"]
    if preset == "acestep":
        return ["uv", "ffmpeg", "acestep"]
    if preset == "full":
        if arm_mac:
            sr = "flashsr" if has_brew else "audiosr"
            return ["uv", "ffmpeg", "acestep", "demucs_mlx", "mlx_whisper", "matchering", "aigm", "mflux", sr, "mlx_rvc"]
        return ["uv", "ffmpeg", "acestep", "demucs", "whisper", "matchering", "aigm", "audiosr"]
    raise ValueError(f"Unknown preset '{preset}'. Choose from: essential, acestep, full")


# ── Process helper ───────────────────────────────────────────────────────────

def _run_stream(
    argv: list[str],
    env: dict[str, str],
    cwd: Path | None = None,
    on_line: Callable[[str], None] | None = None,
    cancel: Callable[[], bool] | None = None,
    timeout: float = 3600.0,
) -> tuple[int, str]:
    proc = subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        cwd=str(cwd) if cwd else None,
        env=env,
        bufsize=0,
    )
    q: "queue.Queue[bytes | None]" = queue.Queue()

    def _reader():
        buf = b""
        assert proc.stdout is not None
        while True:
            chunk = proc.stdout.read(4096)
            if not chunk:
                break
            buf += chunk
            parts = re.split(rb"[\r\n]", buf)
            buf = parts.pop()
            for part in parts:
                q.put(part)
        if buf:
            q.put(buf)
        q.put(None)

    threading.Thread(target=_reader, daemon=True).start()
    lines: list[str] = []
    t0 = time.monotonic()
    try:
        while True:
            if cancel and cancel():
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise RuntimeError("Cancelled")
            if time.monotonic() - t0 > timeout:
                proc.kill()
                raise TimeoutError(f"Command timed out after {int(timeout)}s: {' '.join(argv[:3])}")
            try:
                item = q.get(timeout=0.15)
            except queue.Empty:
                if proc.poll() is not None:
                    break
                continue
            if item is None:
                break
            text = item.decode("utf-8", "replace").strip()
            if text:
                lines.append(text)
                if on_line:
                    on_line(text)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
    code = proc.wait()
    return code, "\n".join(lines[-80:])


# ── uv bootstrap with verified SHA-256 ───────────────────────────────────────

def uv_target_triple() -> str:
    sys_name = platform.system()
    arch = platform.machine().lower()
    if sys_name == "Darwin":
        a = "aarch64" if arch in ("arm64", "aarch64") else "x86_64"
        return f"{a}-apple-darwin"
    if sys_name == "Linux":
        a = "aarch64" if arch in ("arm64", "aarch64") else "x86_64"
        return f"{a}-unknown-linux-gnu"
    raise RuntimeError(f"Unsupported platform for container uv bootstrap: {sys_name}/{arch}")


def find_uv(root: Path | None = None) -> str | None:
    local = bin_dir(root) / "uv"
    if local.is_file() and os.access(local, os.X_OK):
        return str(local)
    for cand in (shutil.which("uv"), "/opt/homebrew/bin/uv", "/usr/local/bin/uv", os.path.expanduser("~/.local/bin/uv")):
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def install_uv(
    root: Path | None = None,
    on_line: Callable[[str], None] | None = None,
    session=None,
) -> Path:
    """Install standalone `uv` into `<container>/bin/uv` with SHA-256 verification."""
    r = ensure_layout(root)
    dst = bin_dir(r) / "uv"
    if dst.is_file() and os.access(dst, os.X_OK):
        if on_line:
            on_line(f"uv already installed in container: {dst}")
        return dst

    triple = uv_target_triple()
    tar_name = f"uv-{triple}.tar.gz"
    tar_url = f"{UV_RELEASE_BASE}/{tar_name}"
    sha_url = f"{tar_url}.sha256"
    s = session or requests

    if on_line:
        on_line(f"Downloading {tar_name} + SHA-256 checksum…")
    sha_resp = s.get(sha_url, timeout=30)
    sha_resp.raise_for_status()
    expected_sha = sha_resp.text.strip().split()[0].lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        raise RuntimeError(f"Invalid SHA-256 digest from {sha_url}")

    tar_resp = s.get(tar_url, timeout=180)
    tar_resp.raise_for_status()
    blob = tar_resp.content
    actual_sha = hashlib.sha256(blob).hexdigest().lower()
    if actual_sha != expected_sha:
        raise RuntimeError(f"SHA-256 mismatch for {tar_name}: expected {expected_sha}, got {actual_sha}")

    if on_line:
        on_line(f"SHA-256 verified ({actual_sha[:12]}…), extracting into {bin_dir(r)}")

    extracted = False
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
        for member in tf.getmembers():
            base = Path(member.name).name
            if member.isfile() and base in ("uv", "uvx"):
                fh = tf.extractfile(member)
                if fh is None:
                    continue
                target = bin_dir(r) / base
                tmp = target.with_suffix(".tmp")
                tmp.write_bytes(fh.read())
                tmp.chmod(tmp.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                tmp.replace(target)
                if base == "uv":
                    extracted = True
    if not extracted or not dst.is_file():
        raise RuntimeError("uv binary not found inside downloaded archive")
    return dst


def _require_uv(root: Path, on_line: Callable[[str], None] | None = None) -> str:
    uv = find_uv(root)
    if uv:
        return uv
    return str(install_uv(root, on_line=on_line))


# ── Component detection ──────────────────────────────────────────────────────

def _component_installed(spec: ComponentSpec, root: Path) -> tuple[bool, str, bool]:
    """Return (installed, path, in_container)."""
    r_str = str(root.resolve())
    if spec.id == "uv":
        local = bin_dir(root) / "uv"
        if local.is_file() and os.access(local, os.X_OK):
            return True, str(local), True
        sys_uv = find_uv(root)
        return (True, sys_uv, False) if sys_uv else (False, "", False)

    if spec.id == "acestep":
        adir = acestep_dir(root)
        api_py = adir / "acestep" / "api_server.py"
        venv_py = adir / ".venv" / "bin" / "python"
        if adir.is_dir() and api_py.is_file() and venv_py.is_file():
            return True, str(adir), True
        return False, "", False

    if spec.id == "matchering":
        local_py = venvs_dir(root) / "matchering" / "bin" / "python"
        if local_py.is_file() and os.access(local_py, os.X_OK):
            return True, str(local_py), True
        exe = tools_mod.find_executable("matchering")
        return (True, exe, exe.startswith(r_str)) if exe else (False, "", False)

    if spec.id == "ffmpeg":
        local_ff = bin_dir(root) / "ffmpeg"
        if local_ff.is_file() and os.access(local_ff, os.X_OK):
            return True, str(local_ff), True
        exe = shutil.which("ffmpeg") or tools_mod.find_executable("ffmpeg")
        return (True, exe, exe.startswith(r_str)) if exe else (False, "", False)

    if spec.tool_id:
        exe = tools_mod.find_executable(spec.tool_id)
        if exe:
            return True, exe, str(Path(exe).resolve()).startswith(r_str)
    return False, "", False


# ── Install / uninstall individual components ────────────────────────────────

def _install_ffmpeg(root: Path, uv: str, env: dict[str, str], on_line, cancel) -> str:
    local_ff = bin_dir(root) / "ffmpeg"
    if local_ff.is_file() and os.access(local_ff, os.X_OK):
        return str(local_ff)
    vdir = venvs_dir(root) / "ffmpeg"
    if on_line:
        on_line("Creating isolated ffmpeg venv (imageio-ffmpeg)…")
    code, out = _run_stream([uv, "venv", "--python", DEFAULT_PYTHON_VERSION, str(vdir)], env, on_line=on_line, cancel=cancel)
    if code != 0:
        raise RuntimeError(f"uv venv for ffmpeg failed:\n{out}")
    code, out = _run_stream([uv, "pip", "install", "-p", str(vdir), "imageio-ffmpeg"], env, on_line=on_line, cancel=cancel)
    if code != 0:
        raise RuntimeError(f"imageio-ffmpeg install failed:\n{out}")
    vpy = vdir / "bin" / "python"
    proc = subprocess.run(
        [str(vpy), "-c", "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())"],
        capture_output=True, text=True, check=True, env=env,
    )
    src_bin = Path(proc.stdout.strip())
    if not src_bin.is_file():
        raise RuntimeError(f"imageio-ffmpeg binary not found at {src_bin}")
    if local_ff.exists() or local_ff.is_symlink():
        local_ff.unlink()
    local_ff.symlink_to(src_bin)
    if on_line:
        on_line(f"Linked container ffmpeg → {src_bin}")
    return str(local_ff)


def _install_acestep(root: Path, uv: str, env: dict[str, str], on_line, cancel) -> str:
    adir = acestep_dir(root)
    if not shutil.which("git"):
        raise RuntimeError("git is required to install ACE-Step 1.5 (install Xcode Command Line Tools or git)")
    if not (adir / ".git").is_dir():
        if adir.exists():
            shutil.rmtree(adir)
        if on_line:
            on_line(f"Cloning {ACESTEP_REPO_URL} into {adir}…")
        code, out = _run_stream(
            ["git", "clone", "--depth", "1", ACESTEP_REPO_URL, str(adir)],
            env, on_line=on_line, cancel=cancel, timeout=900,
        )
        if code != 0:
            raise RuntimeError(f"git clone ACE-Step-1.5 failed:\n{out}")
    else:
        if on_line:
            on_line(f"ACE-Step 1.5 repository already present at {adir}; syncing environment…")
    if on_line:
        on_line("Running `uv sync` for ACE-Step 1.5 (first run downloads PyTorch/MLX wheels)…")
    code, out = _run_stream(
        [uv, "sync", "--python", DEFAULT_PYTHON_VERSION],
        env, cwd=adir, on_line=on_line, cancel=cancel, timeout=3600,
    )
    if code != 0:
        raise RuntimeError(f"ACE-Step `uv sync` failed:\n{out}")
    return str(adir)


def _install_one(spec: ComponentSpec, root: Path, env: dict[str, str], on_line, cancel) -> str:
    if spec.apple_silicon_only and not tools_mod.is_apple_silicon():
        raise RuntimeError(f"{spec.label} requires Apple Silicon (macOS arm64)")

    if spec.kind == "uv":
        return str(install_uv(root, on_line=on_line))

    uv = _require_uv(root, on_line=on_line)

    if spec.kind == "ffmpeg":
        return _install_ffmpeg(root, uv, env, on_line, cancel)

    if spec.kind == "acestep":
        return _install_acestep(root, uv, env, on_line, cancel)

    if spec.kind == "uv_tool":
        pkg_spec = spec.spec
        if spec.id == "aigm" and not tools_mod.is_apple_silicon():
            pkg_spec = pkg_spec.replace("aigm-detector[mlx]", "aigm-detector")
        if on_line:
            on_line(f"Installing {spec.label} via uv tool…")
        code, out = _run_stream(
            [uv, "tool", "install", "--force", "--python", DEFAULT_PYTHON_VERSION, pkg_spec],
            env, on_line=on_line, cancel=cancel, timeout=3600,
        )
        if code != 0:
            raise RuntimeError(f"uv tool install {spec.id} failed:\n{out}")
        ok, path, _ = _component_installed(spec, root)
        return path if ok else str(bin_dir(root))

    if spec.kind == "venv_pkg":
        vdir = venvs_dir(root) / spec.id
        if on_line:
            on_line(f"Creating isolated venv for {spec.label}…")
        code, out = _run_stream(
            [uv, "venv", "--python", DEFAULT_PYTHON_VERSION, str(vdir)],
            env, on_line=on_line, cancel=cancel,
        )
        if code != 0:
            raise RuntimeError(f"uv venv {spec.id} failed:\n{out}")
        code, out = _run_stream(
            [uv, "pip", "install", "-p", str(vdir), spec.spec],
            env, on_line=on_line, cancel=cancel, timeout=1800,
        )
        if code != 0:
            raise RuntimeError(f"uv pip install {spec.spec} failed:\n{out}")
        return str(vdir / "bin" / "python")

    if spec.kind == "brew":
        brew = shutil.which("brew")
        if not brew:
            raise RuntimeError(f"{spec.label} requires Homebrew (`brew install {spec.spec}`)")
        if on_line:
            on_line(f"Installing {spec.spec} via Homebrew…")
        code, out = _run_stream([brew, "install", spec.spec], env, on_line=on_line, cancel=cancel, timeout=1800)
        if code != 0:
            raise RuntimeError(f"brew install {spec.spec} failed:\n{out}")
        return shutil.which(spec.spec) or spec.spec

    raise ValueError(f"Unsupported component kind: {spec.kind}")


# ── Managed ACE-Step 1.5 service ─────────────────────────────────────────────

class AceStepService:
    """Lifecycle manager for the container-hosted ACE-Step 1.5 REST API server."""

    def __init__(self):
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._log_fh = None
        self._url: str = "http://127.0.0.1:8001"
        self._root: Path | None = None

    def _is_proc_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _probe_health(self, url: str, timeout: float = 2.0) -> bool:
        try:
            r = requests.get(f"{url.rstrip('/')}/health", timeout=timeout)
            return r.status_code < 500
        except requests.RequestException:
            return False

    def log_path(self, root: Path | None = None) -> Path:
        r = root or self._root or container_root()
        return logs_dir(r) / "acestep.log"

    def logs(self, tail: int = 80, root: Path | None = None) -> list[str]:
        lp = self.log_path(root)
        if not lp.is_file():
            return []
        try:
            lines = lp.read_text("utf-8", errors="replace").splitlines()
            return lines[-max(1, int(tail)):]
        except OSError:
            return []

    def tail_logs(self, tail: int = 80, root: Path | None = None) -> list[str]:
        return self.logs(tail=tail, root=root)

    def status(
        self,
        url: str | None = None,
        root: Path | None = None,
        host: str | None = None,
        port: int | None = None,
    ) -> dict[str, Any]:
        r = root or container_root()
        if url:
            target_url = url.rstrip("/")
        elif host is not None or port is not None:
            target_url = f"http://{host or '127.0.0.1'}:{int(port or 8001)}"
        else:
            target_url = (self._url or "http://127.0.0.1:8001").rstrip("/")
        installed, adir, _ = _component_installed(COMPONENT_MAP["acestep"], r)
        with self._lock:
            running = self._is_proc_alive()
            pid = self._proc.pid if running and self._proc else None
        reachable = self._probe_health(target_url, timeout=1.5)
        return {
            "installed": installed,
            "dir": adir or str(acestep_dir(r)),
            "managed": running,
            "managed_running": running,
            "running": bool(running or reachable),
            "pid": pid,
            "reachable": reachable,
            "url": target_url,
            "log_path": str(self.log_path(r)),
            "log_tail": self.logs(25, r),
        }

    def start(
        self,
        host: str = "127.0.0.1",
        port: int = 8001,
        wait: bool = True,
        timeout: float = 180.0,
        root: Path | None = None,
        progress=None,
        cancel=None,
    ) -> dict[str, Any]:
        r = ensure_layout(root)
        url = f"http://{host}:{int(port)}"
        installed, adir_str, _ = _component_installed(COMPONENT_MAP["acestep"], r)
        if not installed:
            raise RuntimeError(
                "ACE-Step 1.5 is not installed in the container yet. Run container install (acestep) first."
            )
        if self._probe_health(url, timeout=1.5):
            if progress:
                progress(1.0, f"ACE-Step 1.5 already reachable at {url}")
            return self.status(url=url, root=r)

        with self._lock:
            if self._is_proc_alive():
                self.stop()
            uv = find_uv(r)
            adir = Path(adir_str)
            venv_api = adir / ".venv" / "bin" / "acestep-api"
            venv_py = adir / ".venv" / "bin" / "python"
            if venv_api.is_file():
                argv = [str(venv_api), "--host", str(host), "--port", str(int(port))]
            elif uv:
                argv = [uv, "run", "--no-sync", "acestep-api", "--host", str(host), "--port", str(int(port))]
            else:
                argv = [str(venv_py), str(adir / "acestep" / "api_server.py"), "--host", str(host), "--port", str(int(port))]

            extra: dict[str, str] = {
                "TOKENIZERS_PARALLELISM": "false",
                "ACESTEP_INIT_LLM": "auto",
            }
            if tools_mod.is_apple_silicon():
                extra["ACESTEP_LM_BACKEND"] = "mlx"

            env = container_env(r, extra=extra)
            log_path = logs_dir(r) / "acestep.log"
            self._log_fh = open(log_path, "ab")
            self._log_fh.write(f"\n=== Starting ACE-Step 1.5 at {time.strftime('%Y-%m-%d %H:%M:%S')} ({url}) ===\n".encode())
            self._log_fh.flush()
            self._proc = subprocess.Popen(
                argv,
                cwd=str(adir),
                env=env,
                stdout=self._log_fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            self._url = url
            self._root = r

        if progress:
            progress(0.15, f"Starting ACE-Step 1.5 server on {url}…")

        if not wait:
            return self.status(url=url, root=r)

        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if cancel and cancel():
                self.stop()
                raise RuntimeError("Cancelled")
            if self._probe_health(url, timeout=1.5):
                if progress:
                    progress(1.0, f"ACE-Step 1.5 ready at {url}")
                return self.status(url=url, root=r)
            with self._lock:
                dead = self._proc is not None and self._proc.poll() is not None
                code = self._proc.returncode if dead and self._proc else None
            if dead:
                tail = "\n".join(self.logs(20, r))
                raise RuntimeError(f"ACE-Step 1.5 exited during startup (code {code}).\n{tail}")
            frac = min(0.95, 0.15 + 0.8 * ((time.monotonic() - t0) / max(timeout, 1.0)))
            if progress:
                tail = self.logs(1, r)
                msg = tail[-1] if tail else f"Waiting for ACE-Step 1.5 on {url}…"
                progress(frac, msg[:160])
            time.sleep(0.5)

        return self.status(url=url, root=r)

    def stop(self) -> dict[str, Any]:
        with self._lock:
            proc = self._proc
            self._proc = None
            fh = self._log_fh
            self._log_fh = None
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                try:
                    proc.terminate()
                except OSError:
                    pass
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    proc.kill()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass
        return self.status()


ACESTEP = AceStepService()


# ── Public API ───────────────────────────────────────────────────────────────

def _fmt_bytes(n: int) -> str:
    val = float(max(0, int(n)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{int(val)} B" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} TB"


def status(
    root: Path | None = None,
    acestep_url: str | None = None,
    calc_size: bool = True,
    probe: bool = False,
) -> dict[str, Any]:
    r = root or container_root()
    arm_mac = tools_mod.is_apple_silicon()
    has_brew = shutil.which("brew") is not None
    items_map: dict[str, dict[str, Any]] = {}
    installed_count = 0
    for c in COMPONENTS:
        supported = (not c.apple_silicon_only) or arm_mac
        installed, path, in_cont = _component_installed(c, r)
        if installed:
            installed_count += 1
        items_map[c.id] = {
            "id": c.id,
            "label": c.label,
            "label_ru": c.label_ru,
            "group": c.group,
            "description": c.description,
            "description_ru": c.description_ru,
            "supported": supported,
            "installed": installed,
            "in_container": in_cont,
            "path": path,
            "size_hint": c.size_hint,
            "requires_brew": c.kind == "brew",
            "brew_available": has_brew if c.kind == "brew" else True,
        }
    size_bytes = _dir_size_bytes(r) if ((calc_size or probe) and r.exists()) else 0
    ace_st = ACESTEP.status(url=acestep_url, root=r)
    return {
        "root": str(r),
        "exists": r.is_dir(),
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / (1024 * 1024), 1),
        "size_human": _fmt_bytes(size_bytes),
        "apple_silicon": arm_mac,
        "has_brew": has_brew,
        "has_git": shutil.which("git") is not None,
        "installed_count": installed_count,
        "total_count": len(COMPONENTS),
        "uv": items_map.get("uv", {"installed": False, "in_container": False, "path": ""}),
        "presets": {
            "essential": preset_components("essential", arm_mac),
            "acestep": preset_components("acestep", arm_mac),
            "full": preset_components("full", arm_mac),
        },
        "components": items_map,
        "acestep_service": ace_st,
        "acestep": ace_st,
    }


def install(
    components: list[str] | None = None,
    preset: str | None = None,
    root: Path | None = None,
    progress=None,
    cancel=None,
) -> dict[str, Any]:
    r = ensure_layout(root)
    ids: list[str] = []
    if preset:
        ids.extend(preset_components(preset))
    if components:
        ids.extend(components)
    # preserve order without duplicates
    ordered: list[str] = []
    for cid in ids:
        if cid not in COMPONENT_MAP:
            raise ValueError(f"Unknown container component: {cid}")
        if cid not in ordered:
            ordered.append(cid)
    if not ordered:
        ordered = preset_components("essential")

    # Ensure `uv` comes first whenever any uv-dependent component is requested
    needs_uv = any(COMPONENT_MAP[c].kind in ("uv", "ffmpeg", "acestep", "uv_tool", "venv_pkg") for c in ordered)
    if needs_uv and "uv" not in ordered and not find_uv(r):
        ordered.insert(0, "uv")

    env = container_env(r)
    manifest = _load_manifest(r)
    results: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}
    n = len(ordered)

    for idx, cid in enumerate(ordered):
        if cancel and cancel():
            raise RuntimeError("Cancelled")
        spec = COMPONENT_MAP[cid]
        base = idx / max(n, 1)
        span = 1.0 / max(n, 1)
        if progress:
            progress(base, f"[{idx + 1}/{n}] Installing {spec.label}…")

        def _on_line(line: str, _b=base, _s=span, _lbl=spec.label):
            if progress:
                progress(min(_b + _s * 0.9, 0.99), f"{_lbl}: {line[:140]}")

        try:
            installed_path = _install_one(spec, r, env, _on_line, cancel)
            results[cid] = {"ok": True, "path": installed_path}
            manifest.setdefault("components", {})[cid] = {
                "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "path": installed_path,
                "spec": spec.spec,
            }
            _save_manifest(manifest, r)
        except Exception as e:  # noqa: BLE001
            if str(e) == "Cancelled":
                raise
            errors[cid] = str(e)
            results[cid] = {"ok": False, "error": str(e)}
            if progress:
                progress(min(base + span * 0.95, 0.99), f"{spec.label} failed: {e}")

    if progress:
        progress(1.0, "Container setup finished" if not errors else f"Finished with {len(errors)} error(s)")

    return {
        "ok": not errors,
        "installed": [k for k, v in results.items() if v.get("ok")],
        "results": results,
        "errors": errors,
        "status": status(root=r),
    }


def uninstall(
    components: list[str] | None = None,
    wipe_all: bool = False,
    confirmed: bool = False,
    root: Path | None = None,
) -> dict[str, Any]:
    r = root or container_root()
    if wipe_all:
        if not confirmed:
            raise PermissionError("Removing the entire container requires confirmed=True")
        ACESTEP.stop()
        if r.exists():
            shutil.rmtree(r)
        return {"ok": True, "wiped": True, "root": str(r), "status": status(root=r)}

    ids = list(components or [])
    if not ids:
        raise ValueError("Specify components to uninstall or wipe_all=True")

    env = container_env(r)
    uv = find_uv(r)
    manifest = _load_manifest(r)
    removed: list[str] = []
    errors: dict[str, str] = {}

    for cid in ids:
        if cid not in COMPONENT_MAP:
            errors[cid] = f"Unknown component: {cid}"
            continue
        spec = COMPONENT_MAP[cid]
        try:
            if cid == "acestep":
                ACESTEP.stop()
                adir = acestep_dir(r)
                if adir.exists():
                    shutil.rmtree(adir)
            elif cid == "ffmpeg":
                ff = bin_dir(r) / "ffmpeg"
                if ff.exists() or ff.is_symlink():
                    ff.unlink()
                vd = venvs_dir(r) / "ffmpeg"
                if vd.exists():
                    shutil.rmtree(vd)
            elif cid == "uv":
                for name in ("uv", "uvx"):
                    p = bin_dir(r) / name
                    if p.exists() or p.is_symlink():
                        p.unlink()
            elif spec.kind == "uv_tool":
                if uv and spec.package_name:
                    subprocess.run([uv, "tool", "uninstall", spec.package_name], env=env, capture_output=True)
                td = tools_dir(r) / spec.package_name
                if td.exists():
                    shutil.rmtree(td)
            elif spec.kind == "venv_pkg":
                vd = venvs_dir(r) / cid
                if vd.exists():
                    shutil.rmtree(vd)
            elif spec.kind == "brew":
                brew = shutil.which("brew")
                if brew:
                    subprocess.run([brew, "uninstall", spec.spec], env=env, capture_output=True)
            manifest.get("components", {}).pop(cid, None)
            removed.append(cid)
        except Exception as e:  # noqa: BLE001
            errors[cid] = str(e)

    if r.exists():
        _save_manifest(manifest, r)
    return {"ok": not errors, "removed": removed, "errors": errors, "status": status(root=r)}


# ── CLI ──────────────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m studio.container",
        description="Manage the isolated AI Music Studio application container.",
    )
    parser.add_argument("--dir", default=None, help="Override container root directory (AMS_CONTAINER_DIR).")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show container path, size, installed components, and ACE-Step status.")

    p_inst = sub.add_parser("install", help="Install a preset or explicit components into the container.")
    p_inst.add_argument("--preset", choices=("essential", "acestep", "full"), default=None)
    p_inst.add_argument("components", nargs="*", help="Optional explicit component IDs.")

    p_un = sub.add_parser("uninstall", help="Remove components or wipe the entire container.")
    p_un.add_argument("--all", dest="wipe_all", action="store_true", help="Remove entire container directory.")
    p_un.add_argument("--yes", dest="confirmed", action="store_true", help="Confirm full container removal.")
    p_un.add_argument("components", nargs="*")

    p_ace = sub.add_parser("acestep", help="Start, stop, or inspect the container ACE-Step 1.5 server.")
    p_ace.add_argument("action", choices=("status", "start", "stop", "logs"))
    p_ace.add_argument("--host", default="127.0.0.1")
    p_ace.add_argument("--port", type=int, default=8001)
    p_ace.add_argument("--no-wait", action="store_true")

    args = parser.parse_args(argv)
    root = Path(os.path.expanduser(args.dir)).resolve() if args.dir else None

    if args.cmd == "status":
        print(json.dumps(status(root=root), indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "install":
        def _prog(frac: float, msg: str):
            print(f"[{int(frac * 100):3d}%] {msg}", file=sys.stderr, flush=True)
        res = install(components=args.components or None, preset=args.preset, root=root, progress=_prog)
        print(json.dumps({"ok": res["ok"], "installed": res["installed"], "errors": res["errors"]}, indent=2, ensure_ascii=False))
        return 0 if res["ok"] else 1
    if args.cmd == "uninstall":
        res = uninstall(components=args.components or None, wipe_all=args.wipe_all, confirmed=args.confirmed, root=root)
        print(json.dumps({"ok": res["ok"], "removed": res.get("removed"), "wiped": res.get("wiped", False)}, indent=2, ensure_ascii=False))
        return 0 if res["ok"] else 1
    if args.cmd == "acestep":
        if args.action == "status":
            print(json.dumps(ACESTEP.status(url=f"http://{args.host}:{args.port}", root=root), indent=2, ensure_ascii=False))
        elif args.action == "start":
            def _prog(frac: float, msg: str):
                print(f"[{int(frac * 100):3d}%] {msg}", file=sys.stderr, flush=True)
            print(json.dumps(ACESTEP.start(host=args.host, port=args.port, wait=not args.no_wait, root=root, progress=_prog), indent=2, ensure_ascii=False))
        elif args.action == "stop":
            print(json.dumps(ACESTEP.stop(), indent=2, ensure_ascii=False))
        elif args.action == "logs":
            print("\n".join(ACESTEP.logs(100, root=root)))
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
