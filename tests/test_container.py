"""Tests for the isolated App Container, ACE-Step 1.5 service manager, engine RPCs, and MCP tools."""
from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from studio import audio_io, container, tools as tools_mod
from studio.mcp_server import MCPServer


def _make_fake_uv_tarball(uv_bytes: bytes = b"#!/bin/sh\necho uv 0.9.9\n") -> tuple[bytes, str]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name in ("uv-test/uv", "uv-test/uvx"):
            info = tarfile.TarInfo(name=name)
            info.size = len(uv_bytes)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(uv_bytes))
    blob = buf.getvalue()
    return blob, hashlib.sha256(blob).hexdigest()


class _FakeResponse:
    def __init__(self, *, text: str = "", content: bytes = b"", status_code: int = 200):
        self.text = text
        self.content = content
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _FakeSession:
    def __init__(self, mapping: dict[str, _FakeResponse]):
        self.mapping = mapping

    def get(self, url: str, timeout: int = 30):
        for suffix, resp in self.mapping.items():
            if url.endswith(suffix):
                return resp
        raise AssertionError(f"Unexpected URL fetched: {url}")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_container_layout_env_and_status(tmp_path, monkeypatch):
    croot = tmp_path / "app-container"
    monkeypatch.setenv("AMS_CONTAINER_DIR", str(croot))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-do-not-leak")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:secret")

    assert container.container_root() == croot.resolve()
    st_before = container.status(root=croot, acestep_url="http://127.0.0.1:1")
    assert st_before["exists"] is False
    assert st_before["root"] == str(croot)
    assert set(st_before["presets"].keys()) == {"essential", "acestep", "full"}
    assert st_before["acestep"]["installed"] is False
    assert st_before["acestep"]["reachable"] is False

    container.ensure_layout(croot)
    for sub in ("bin", "tools", "python", "venvs", "services", "cache/uv", "cache/huggingface", "logs"):
        assert (croot / sub).is_dir()

    env = container.container_env(croot)
    assert env["UV_TOOL_DIR"] == str(croot / "tools")
    assert env["UV_TOOL_BIN_DIR"] == str(croot / "bin")
    assert env["HF_HOME"] == str(croot / "cache" / "huggingface")
    assert env["PATH"].startswith(str(croot / "bin") + os.pathsep)
    assert "OPENAI_API_KEY" not in env
    assert "TELEGRAM_BOT_TOKEN" not in env


def test_install_uv_sha256_verified_and_rejects_tampered(tmp_path):
    croot = tmp_path / "uv-ok"
    blob, sha = _make_fake_uv_tarball()
    ok_sess = _FakeSession({
        ".tar.gz.sha256": _FakeResponse(text=f"{sha}  uv-test.tar.gz\n"),
        ".tar.gz": _FakeResponse(content=blob),
    })
    uv_bin = container.install_uv(croot, session=ok_sess)
    assert uv_bin == croot / "bin" / "uv"
    assert uv_bin.is_file() and os.access(uv_bin, os.X_OK)
    assert (croot / "bin" / "uvx").is_file()

    # Tampered tarball MUST be rejected before extraction
    bad_root = tmp_path / "uv-bad"
    bad_sess = _FakeSession({
        ".tar.gz.sha256": _FakeResponse(text=f"{'0' * 64}  uv-test.tar.gz\n"),
        ".tar.gz": _FakeResponse(content=blob),
    })
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        container.install_uv(bad_root, session=bad_sess)
    assert not (bad_root / "bin" / "uv").exists()


def test_container_binary_priority_in_tools_and_audio_io(tmp_path, monkeypatch):
    croot = tmp_path / "prio-container"
    monkeypatch.setenv("AMS_CONTAINER_DIR", str(croot))
    container.ensure_layout(croot)

    fake_ff = croot / "bin" / "ffmpeg"
    fake_ff.write_text("#!/bin/sh\nexit 0\n", "utf-8")
    fake_ff.chmod(0o755)

    fake_demucs = croot / "bin" / "demucs"
    fake_demucs.write_text("#!/bin/sh\nexit 0\n", "utf-8")
    fake_demucs.chmod(0o755)

    fake_match_py = croot / "venvs" / "matchering" / "bin" / "python"
    fake_match_py.parent.mkdir(parents=True, exist_ok=True)
    fake_match_py.write_text("#!/bin/sh\nexit 0\n", "utf-8")
    fake_match_py.chmod(0o755)

    assert audio_io.ffmpeg_bin() == str(fake_ff)
    assert audio_io.have_ffmpeg() is True
    assert tools_mod.find_executable("demucs") == str(fake_demucs)
    assert tools_mod.find_executable("matchering") == str(fake_match_py)

    st = container.status(root=croot, acestep_url="http://127.0.0.1:1")
    by_id = st["components"]
    assert by_id["ffmpeg"]["installed"] is True and by_id["ffmpeg"]["in_container"] is True
    assert by_id["matchering"]["installed"] is True and by_id["matchering"]["in_container"] is True
    assert st["uv"]["in_container"] is False
    assert "size_human" in st and "acestep_service" in st


def test_container_uninstall_and_wipe_all_guard(tmp_path, monkeypatch):
    croot = tmp_path / "wipe-container"
    monkeypatch.setenv("AMS_CONTAINER_DIR", str(croot))
    container.ensure_layout(croot)
    ff = croot / "bin" / "ffmpeg"
    ff.write_text("#!/bin/sh\nexit 0\n", "utf-8")
    ff.chmod(0o755)

    # Individual component removal
    res = container.uninstall(components=["ffmpeg"], root=croot)
    assert res["ok"] is True
    assert "ffmpeg" in res["removed"]
    assert not ff.exists()

    # Full container wipe MUST refuse without confirmed=True
    with pytest.raises(PermissionError, match="confirmed=True"):
        container.uninstall(wipe_all=True, confirmed=False, root=croot)
    assert croot.is_dir()

    # Confirmed wipe removes entire directory cleanly
    res2 = container.uninstall(wipe_all=True, confirmed=True, root=croot)
    assert res2["ok"] is True and res2["wiped"] is True
    assert not croot.exists()


def test_acestep_service_lifecycle_with_mock_api(tmp_path, monkeypatch):
    croot = tmp_path / "ace-container"
    monkeypatch.setenv("AMS_CONTAINER_DIR", str(croot))
    container.ensure_layout(croot)

    # Build a fake ACE-Step 1.5 installation whose `.venv/bin/acestep-api` runs a real tiny HTTP /health server
    adir = container.acestep_dir(croot)
    (adir / "acestep").mkdir(parents=True, exist_ok=True)
    (adir / "acestep" / "api_server.py").write_text("# mock\n", "utf-8")
    venv_bin = adir / ".venv" / "bin"
    venv_bin.mkdir(parents=True, exist_ok=True)
    (venv_bin / "python").symlink_to(sys.executable)

    api_script = venv_bin / "acestep-api"
    api_script.write_text(
        f"#!{sys.executable}\n"
        "import argparse, http.server, json, signal, sys\n"
        "ap = argparse.ArgumentParser()\n"
        "ap.add_argument('--host', default='127.0.0.1')\n"
        "ap.add_argument('--port', type=int, default=8001)\n"
        "a = ap.parse_args()\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        self.send_response(200)\n"
        "        self.send_header('Content-Type', 'application/json')\n"
        "        self.end_headers()\n"
        "        self.wfile.write(json.dumps({'status': 'ok'}).encode())\n"
        "    def log_message(self, *args): pass\n"
        "srv = http.server.HTTPServer((a.host, a.port), H)\n"
        "print('Mock ACE-Step listening', flush=True)\n"
        "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))\n"
        "srv.serve_forever()\n",
        "utf-8",
    )
    api_script.chmod(api_script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    port = _free_port()
    svc = container.AceStepService()
    try:
        st0 = svc.status(url=f"http://127.0.0.1:{port}", root=croot)
        assert st0["installed"] is True
        assert st0["reachable"] is False

        st1 = svc.start(host="127.0.0.1", port=port, wait=True, timeout=10.0, root=croot)
        assert st1["managed_running"] is True
        assert st1["reachable"] is True
        assert st1["pid"] is not None
        assert any("Mock ACE-Step listening" in line for line in svc.logs(20, croot))
    finally:
        st2 = svc.stop()
        assert st2["managed_running"] is False


def test_engine_and_mcp_container_tools(tmp_path, monkeypatch):
    croot = tmp_path / "rpc-container"
    proj = tmp_path / "project"
    monkeypatch.setenv("AMS_CONTAINER_DIR", str(croot))

    # Test via MCPServer directly (in-process, fast, deterministic)
    srv = MCPServer(out=io.StringIO(), project_root=proj, lang="en")
    st_res = srv.call_tool("container_status", {})
    assert st_res["root"] == str(croot.resolve())
    assert "presets" in st_res

    # Static resource studio://container
    r_data = json.loads(srv.read_resource("studio://container")["contents"][0]["text"])
    assert r_data["root"] == str(croot.resolve())

    # Wipe guard through MCP tool
    with pytest.raises(PermissionError, match="confirmed=True"):
        srv.call_tool("container_install", {"action": "uninstall", "wipe_all": True, "confirmed": False})

    # ACE-Step service status via MCP tool
    ace_res = srv.call_tool("acestep_service", {"action": "status", "url": "http://127.0.0.1:1"})
    assert ace_res["installed"] is False and ace_res["reachable"] is False

    # Engine server RPC round-trip for container.status & mcp.status
    proc = subprocess.Popen(
        [sys.executable, "-m", "studio.engine_server"],
        cwd=str(Path(__file__).resolve().parent.parent),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "AMS_CONTAINER_DIR": str(croot)},
    )
    try:
        ready = json.loads(proc.stdout.readline())
        assert ready["event"] == "ready"
        proc.stdin.write(json.dumps({"id": 1, "method": "container.status", "params": {"acestep_url": "http://127.0.0.1:1"}}) + "\n")
        proc.stdin.write(json.dumps({"id": 2, "method": "mcp.status", "params": {"root": str(proj), "lang": "ru"}}) + "\n")
        proc.stdin.write(json.dumps({"id": 3, "method": "mcp.test", "params": {"root": str(proj), "lang": "en"}}) + "\n")
        proc.stdin.flush()
        by_req = {}
        for _ in range(3):
            msg = json.loads(proc.stdout.readline())
            by_req[msg["id"]] = msg
        assert "error" not in by_req[1] and by_req[1]["result"]["root"] == str(croot.resolve())
        assert "acestep" in by_req[1]["result"]["components"]
        assert "error" not in by_req[2] and by_req[2]["result"]["tool_count"] == 37
        assert "error" not in by_req[3] and by_req[3]["result"]["ok"] is True and by_req[3]["result"]["tools"] == 37
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)
