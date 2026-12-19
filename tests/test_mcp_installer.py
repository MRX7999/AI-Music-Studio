"""Tests for studio.mcp_installer (client detection, safe atomic config merge, CLI shim, live stdio self-test)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from studio import mcp_installer


def test_mcp_client_detection_install_backup_preserve_and_uninstall(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    croot = tmp_path / "container"
    proj = tmp_path / "music-proj"
    proj.mkdir()
    monkeypatch.setenv("AMS_CONTAINER_DIR", str(croot))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(fake_home / ".config"))

    # Simulate pre-existing Claude Code & Cursor & VS Code setups with unrelated servers
    claude_code_cfg = fake_home / ".claude.json"
    claude_code_cfg.write_text(json.dumps({
        "theme": "dark",
        "mcpServers": {"other-server": {"command": "echo", "args": ["hi"]}},
    }), "utf-8")

    cursor_dir = fake_home / ".cursor"
    cursor_dir.mkdir()
    # Corrupt Cursor config to verify installer refuses to overwrite broken JSON
    (cursor_dir / "mcp.json").write_text("{broken json", "utf-8")

    vscode_dir = (
        fake_home / "Library" / "Application Support" / "Code" / "User"
        if sys.platform == "darwin"
        else fake_home / ".config" / "Code" / "User"
    )
    vscode_dir.mkdir(parents=True)

    st0 = mcp_installer.status(project_root=proj, lang="ru", home=fake_home, croot=croot)
    assert st0["tool_count"] == 37
    assert st0["resource_count"] == 8
    assert st0["prompt_count"] == 4
    by_id = {c["id"]: c for c in st0["clients"]}
    assert by_id["claude_code"]["detected"] is True
    assert by_id["claude_code"]["configured"] is False
    assert by_id["cursor"]["parse_error"] is not None
    assert by_id["vscode"]["detected"] is True

    # Install into Claude Code + VS Code + broken Cursor
    res = mcp_installer.install_clients(
        ["claude_code", "vscode", "cursor"],
        project_root=proj,
        lang="ru",
        load_keychain=True,
        home=fake_home,
        croot=croot,
    )
    assert res["ok"] is False  # cursor had invalid JSON
    assert set(res["installed"]) == {"claude_code", "vscode"}
    assert "cursor" in res["errors"]
    assert "invalid JSON" in res["errors"]["cursor"]
    # Broken Cursor file must remain untouched
    assert (cursor_dir / "mcp.json").read_text("utf-8") == "{broken json"

    # Claude Code config must preserve unrelated keys + create .ams-bak backup
    assert (fake_home / ".claude.json.ams-bak").is_file()
    cc_data = json.loads(claude_code_cfg.read_text("utf-8"))
    assert cc_data["theme"] == "dark"
    assert "other-server" in cc_data["mcpServers"]
    entry = cc_data["mcpServers"][mcp_installer.SERVER_KEY]
    assert entry["env"]["AMS_LOAD_KEYCHAIN"] == "1"
    assert entry["env"]["AMS_CONTAINER_DIR"] == str(croot.resolve())
    assert "--lang" in entry["args"] and "ru" in entry["args"]

    # VS Code uses `servers` + `type: stdio`
    vs_data = json.loads((vscode_dir / "mcp.json").read_text("utf-8"))
    assert vs_data["servers"][mcp_installer.SERVER_KEY]["type"] == "stdio"

    # CLI shim exists and is executable
    shim = Path(res["shim_path"])
    assert shim.is_file() and os.access(shim, os.X_OK)
    assert "studio_mcp.py" in shim.read_text("utf-8")

    # Status now reports up_to_date for both
    st1 = mcp_installer.status(project_root=proj, lang="ru", load_keychain=True, home=fake_home, croot=croot)
    by_id1 = {c["id"]: c for c in st1["clients"]}
    assert by_id1["claude_code"]["configured"] is True and by_id1["claude_code"]["up_to_date"] is True
    assert by_id1["vscode"]["configured"] is True and by_id1["vscode"]["up_to_date"] is True

    # Uninstall removes ONLY ai-music-studio and leaves other-server intact
    un = mcp_installer.uninstall_clients(["claude_code", "vscode"], project_root=proj, home=fake_home, croot=croot)
    assert un["ok"] is True
    cc_after = json.loads(claude_code_cfg.read_text("utf-8"))
    assert "other-server" in cc_after["mcpServers"]
    assert mcp_installer.SERVER_KEY not in cc_after["mcpServers"]


def test_mcp_live_self_test_and_cli(tmp_path, monkeypatch):
    croot = tmp_path / "self-container"
    proj = tmp_path / "self-proj"
    proj.mkdir()
    monkeypatch.setenv("AMS_CONTAINER_DIR", str(croot))

    res = mcp_installer.self_test(project_root=proj, lang="en", croot=croot)
    assert res["ok"] is True, res
    assert res["protocol_version"] == "2025-11-25"
    assert res["tools"] == 37
    assert res["resources"] == 6
    assert res["prompts"] == 4

    # Also verify CLI `python -m studio.mcp_installer test`
    proc = subprocess.run(
        [sys.executable, "-m", "studio.mcp_installer", "--project", str(proj), "test"],
        cwd=str(Path(__file__).resolve().parent.parent),
        capture_output=True,
        text=True,
        env={**os.environ, "AMS_CONTAINER_DIR": str(croot)},
        check=True,
    )
    cli_data = json.loads(proc.stdout)
    assert cli_data["ok"] is True and cli_data["tools"] == 37
