"""Auto-detect, install, uninstall, and self-test AI Music Studio's MCP server across AI clients.

Supports Claude Desktop, Claude Code, Cursor, Windsurf, and VS Code on macOS and Linux.
All edits to existing client config files:
  - parse existing JSON strictly (never overwrite corrupted user files);
  - create a timestamped `.bak` copy on first edit;
  - modify only the `ai-music-studio` server entry under `mcpServers` (or `servers` for VS Code);
  - write atomically via a temporary file and rename.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shlex
import shutil
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import container as container_mod

SERVER_KEY = "ai-music-studio"


@dataclass(frozen=True)
class ClientSpec:
    id: str
    name: str
    config_path: Path
    root_key: str               # "mcpServers" or "servers" (VS Code)
    app_paths: tuple[Path, ...]
    cli_names: tuple[str, ...] = ()
    include_stdio_type: bool = False


def _default_clients(home: Path | None = None) -> list[ClientSpec]:
    h = home or Path.home()
    is_mac = platform.system() == "Darwin"
    if is_mac:
        claude_cfg = h / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        vscode_cfg = h / "Library" / "Application Support" / "Code" / "User" / "mcp.json"
    else:
        xdg_cfg = Path(os.path.expanduser(os.environ.get("XDG_CONFIG_HOME") or str(h / ".config")))
        claude_cfg = xdg_cfg / "Claude" / "claude_desktop_config.json"
        vscode_cfg = xdg_cfg / "Code" / "User" / "mcp.json"

    return [
        ClientSpec(
            id="claude_desktop",
            name="Claude Desktop",
            config_path=claude_cfg,
            root_key="mcpServers",
            app_paths=(Path("/Applications/Claude.app"), claude_cfg.parent),
        ),
        ClientSpec(
            id="claude_code",
            name="Claude Code",
            config_path=h / ".claude.json",
            root_key="mcpServers",
            app_paths=(h / ".claude", h / ".claude.json"),
            cli_names=("claude",),
        ),
        ClientSpec(
            id="cursor",
            name="Cursor",
            config_path=h / ".cursor" / "mcp.json",
            root_key="mcpServers",
            app_paths=(Path("/Applications/Cursor.app"), h / ".cursor"),
            cli_names=("cursor",),
        ),
        ClientSpec(
            id="windsurf",
            name="Windsurf",
            config_path=h / ".codeium" / "windsurf" / "mcp_config.json",
            root_key="mcpServers",
            app_paths=(Path("/Applications/Windsurf.app"), h / ".codeium" / "windsurf"),
            cli_names=("windsurf",),
        ),
        ClientSpec(
            id="vscode",
            name="VS Code",
            config_path=vscode_cfg,
            root_key="servers",
            app_paths=(Path("/Applications/Visual Studio Code.app"), vscode_cfg.parent),
            cli_names=("code",),
            include_stdio_type=True,
        ),
    ]


def engine_root() -> Path:
    return Path(__file__).resolve().parent.parent


def build_server_entry(
    project_root: str | Path,
    lang: str = "en",
    load_keychain: bool = False,
    acestep_url: str | None = None,
    python_path: str | None = None,
    include_stdio_type: bool = False,
    croot: Path | None = None,
) -> dict[str, Any]:
    py = str(python_path or sys.executable)
    eroot = engine_root()
    script = eroot / "studio_mcp.py"
    proj = str(Path(os.path.expanduser(str(project_root))).resolve())
    lang_code = "ru" if lang == "ru" else "en"
    cont = str((croot or container_mod.container_root()).resolve())

    if script.is_file():
        args = [str(script), "--project", proj, "--lang", lang_code]
        env: dict[str, str] = {
            "AMS_CONTAINER_DIR": cont,
            "AMS_LOAD_KEYCHAIN": "1" if load_keychain else "0",
        }
    else:
        args = ["-m", "studio.mcp_server", "--project", proj, "--lang", lang_code]
        env = {
            "PYTHONPATH": str(eroot),
            "AMS_CONTAINER_DIR": cont,
            "AMS_LOAD_KEYCHAIN": "1" if load_keychain else "0",
        }
    if acestep_url:
        env["ACESTEP_API_URL"] = acestep_url

    entry: dict[str, Any] = {
        "command": py,
        "args": args,
        "env": env,
    }
    if include_stdio_type:
        entry["type"] = "stdio"
    return entry


def write_cli_shim(
    project_root: str | Path,
    lang: str = "en",
    load_keychain: bool = False,
    acestep_url: str | None = None,
    python_path: str | None = None,
    croot: Path | None = None,
) -> Path:
    """Write a standalone executable launcher inside `<container>/bin/ai-music-studio-mcp`."""
    r = container_mod.ensure_layout(croot)
    entry = build_server_entry(
        project_root=project_root,
        lang=lang,
        load_keychain=load_keychain,
        acestep_url=acestep_url,
        python_path=python_path,
        croot=r,
    )
    shim = container_mod.bin_dir(r) / "ai-music-studio-mcp"
    lines = ["#!/usr/bin/env bash", "set -euo pipefail"]
    for k, v in entry["env"].items():
        lines.append(f'export {k}="${{{k}:-{shlex.quote(v)}}}"')
    cmd_parts = [shlex.quote(entry["command"])] + [shlex.quote(a) for a in entry["args"]]
    lines.append("exec " + " ".join(cmd_parts) + ' "$@"')
    tmp = shim.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n", "utf-8")
    tmp.chmod(tmp.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    tmp.replace(shim)
    return shim


def _detect_installed(spec: ClientSpec) -> bool:
    for p in spec.app_paths:
        if p.exists():
            return True
    for name in spec.cli_names:
        if shutil.which(name):
            return True
    return False


def _read_config(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    if not path.is_file():
        return {}, None
    try:
        raw = path.read_text("utf-8").strip()
        if not raw:
            return {}, None
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None, f"{path.name} root must be a JSON object"
        return data, None
    except (OSError, ValueError) as e:
        return None, str(e)


def _write_config_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        bak = path.with_name(path.name + ".ams-bak")
        if not bak.exists():
            shutil.copy2(path, bak)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", "utf-8")
    tmp.replace(path)


def status(
    project_root: str | Path,
    lang: str = "en",
    load_keychain: bool = False,
    acestep_url: str | None = None,
    python_path: str | None = None,
    home: Path | None = None,
    croot: Path | None = None,
) -> dict[str, Any]:
    from . import mcp_server

    entry = build_server_entry(
        project_root=project_root,
        lang=lang,
        load_keychain=load_keychain,
        acestep_url=acestep_url,
        python_path=python_path,
        croot=croot,
    )
    clients_out: list[dict[str, Any]] = []
    configured_count = 0
    detected_count = 0

    for spec in _default_clients(home=home):
        app_installed = _detect_installed(spec)
        if app_installed:
            detected_count += 1
        cfg, parse_err = _read_config(spec.config_path)
        current = None
        if cfg is not None:
            section = cfg.get(spec.root_key)
            if isinstance(section, dict) and isinstance(section.get(SERVER_KEY), dict):
                current = section[SERVER_KEY]
        expected = build_server_entry(
            project_root=project_root,
            lang=lang,
            load_keychain=load_keychain,
            acestep_url=acestep_url,
            python_path=python_path,
            include_stdio_type=spec.include_stdio_type,
            croot=croot,
        )
        configured = current is not None
        if configured:
            configured_count += 1
        clients_out.append({
            "id": spec.id,
            "name": spec.name,
            "config_path": str(spec.config_path),
            "root_key": spec.root_key,
            "detected": app_installed,
            "configured": configured,
            "up_to_date": configured and (current == expected),
            "parse_error": parse_err,
        })

    snippet_obj = {"mcpServers": {SERVER_KEY: entry}}
    shim = container_mod.bin_dir(croot) / "ai-music-studio-mcp"
    claude_cmd_parts = [
        "claude", "mcp", "add", SERVER_KEY,
        "-e", f"AMS_CONTAINER_DIR={entry['env']['AMS_CONTAINER_DIR']}",
        "-e", f"AMS_LOAD_KEYCHAIN={entry['env']['AMS_LOAD_KEYCHAIN']}",
    ]
    if "ACESTEP_API_URL" in entry["env"]:
        claude_cmd_parts += ["-e", f"ACESTEP_API_URL={entry['env']['ACESTEP_API_URL']}"]
    claude_cmd_parts += ["--", entry["command"]] + entry["args"]

    return {
        "server_key": SERVER_KEY,
        "python_path": entry["command"],
        "engine_dir": str(engine_root()),
        "project_root": str(Path(os.path.expanduser(str(project_root))).resolve()),
        "lang": "ru" if lang == "ru" else "en",
        "load_keychain": bool(load_keychain),
        "tool_count": len(mcp_server.TOOL_DEFS),
        "resource_count": len(mcp_server.STATIC_RESOURCES) + len(mcp_server.RESOURCE_TEMPLATES),
        "prompt_count": len(mcp_server.PROMPTS),
        "shim_path": str(shim),
        "shim_exists": shim.is_file(),
        "detected_count": detected_count,
        "configured_count": configured_count,
        "clients": clients_out,
        "snippet_json": json.dumps(snippet_obj, indent=2, ensure_ascii=False),
        "claude_cli_cmd": " ".join(shlex.quote(x) for x in claude_cmd_parts),
    }


def install_clients(
    client_ids: list[str] | None,
    project_root: str | Path,
    lang: str = "en",
    load_keychain: bool = False,
    acestep_url: str | None = None,
    python_path: str | None = None,
    home: Path | None = None,
    croot: Path | None = None,
) -> dict[str, Any]:
    specs = {c.id: c for c in _default_clients(home=home)}
    if not client_ids or client_ids == ["detected"]:
        targets = [c.id for c in specs.values() if _detect_installed(c)]
        if not targets:
            # Even if no GUI client was detected, always install the container CLI shim
            shim = write_cli_shim(
                project_root=project_root, lang=lang, load_keychain=load_keychain,
                acestep_url=acestep_url, python_path=python_path, croot=croot,
            )
            return {
                "ok": True,
                "installed": [],
                "errors": {},
                "shim_path": str(shim),
                "status": status(
                    project_root=project_root, lang=lang, load_keychain=load_keychain,
                    acestep_url=acestep_url, python_path=python_path, home=home, croot=croot,
                ),
            }
    else:
        targets = list(client_ids)

    shim = write_cli_shim(
        project_root=project_root, lang=lang, load_keychain=load_keychain,
        acestep_url=acestep_url, python_path=python_path, croot=croot,
    )
    installed: list[str] = []
    errors: dict[str, str] = {}

    for cid in targets:
        if cid not in specs:
            errors[cid] = f"Unknown MCP client: {cid}"
            continue
        spec = specs[cid]
        cfg, err = _read_config(spec.config_path)
        if err is not None or cfg is None:
            errors[cid] = f"Refused to overwrite invalid JSON in {spec.config_path}: {err}"
            continue
        section = cfg.get(spec.root_key)
        if section is None:
            section = {}
            cfg[spec.root_key] = section
        elif not isinstance(section, dict):
            errors[cid] = f"Field '{spec.root_key}' in {spec.config_path} is not a JSON object"
            continue
        section[SERVER_KEY] = build_server_entry(
            project_root=project_root,
            lang=lang,
            load_keychain=load_keychain,
            acestep_url=acestep_url,
            python_path=python_path,
            include_stdio_type=spec.include_stdio_type,
            croot=croot,
        )
        try:
            _write_config_atomic(spec.config_path, cfg)
            installed.append(cid)
        except OSError as e:
            errors[cid] = str(e)

    return {
        "ok": not errors,
        "installed": installed,
        "errors": errors,
        "shim_path": str(shim),
        "status": status(
            project_root=project_root, lang=lang, load_keychain=load_keychain,
            acestep_url=acestep_url, python_path=python_path, home=home, croot=croot,
        ),
    }


def uninstall_clients(
    client_ids: list[str],
    project_root: str | Path,
    lang: str = "en",
    load_keychain: bool = False,
    acestep_url: str | None = None,
    python_path: str | None = None,
    home: Path | None = None,
    croot: Path | None = None,
) -> dict[str, Any]:
    specs = {c.id: c for c in _default_clients(home=home)}
    removed: list[str] = []
    errors: dict[str, str] = {}

    for cid in client_ids:
        if cid not in specs:
            errors[cid] = f"Unknown MCP client: {cid}"
            continue
        spec = specs[cid]
        if not spec.config_path.is_file():
            removed.append(cid)
            continue
        cfg, err = _read_config(spec.config_path)
        if err is not None or cfg is None:
            errors[cid] = f"Cannot parse {spec.config_path}: {err}"
            continue
        section = cfg.get(spec.root_key)
        if isinstance(section, dict) and SERVER_KEY in section:
            section.pop(SERVER_KEY, None)
            try:
                _write_config_atomic(spec.config_path, cfg)
            except OSError as e:
                errors[cid] = str(e)
                continue
        removed.append(cid)

    return {
        "ok": not errors,
        "removed": removed,
        "errors": errors,
        "status": status(
            project_root=project_root, lang=lang, load_keychain=load_keychain,
            acestep_url=acestep_url, python_path=python_path, home=home, croot=croot,
        ),
    }


def self_test(
    project_root: str | Path,
    lang: str = "en",
    python_path: str | None = None,
    croot: Path | None = None,
) -> dict[str, Any]:
    """Spawn the real MCP server over stdio and verify initialize + tools/resources/prompts."""
    entry = build_server_entry(
        project_root=project_root,
        lang=lang,
        load_keychain=False,
        python_path=python_path,
        croot=croot,
    )
    env = os.environ.copy()
    env.update(entry["env"])
    t0 = time.monotonic()
    proc = subprocess.Popen(
        [entry["command"]] + entry["args"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
    )
    try:
        assert proc.stdin is not None and proc.stdout is not None
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "ams-selftest", "version": "1"}
            }},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}},
            {"jsonrpc": "2.0", "id": 4, "method": "prompts/list", "params": {}},
        ]
        for r in reqs:
            proc.stdin.write(json.dumps(r) + "\n")
        proc.stdin.flush()
        proc.stdin.close()

        replies: dict[int, dict[str, Any]] = {}
        for _ in range(4):
            line = proc.stdout.readline()
            if not line:
                break
            msg = json.loads(line)
            if "id" in msg:
                replies[msg["id"]] = msg
        proc.wait(timeout=15)
        init_res = (replies.get(1) or {}).get("result") or {}
        tools_list = ((replies.get(2) or {}).get("result") or {}).get("tools") or []
        res_list = ((replies.get(3) or {}).get("result") or {}).get("resources") or []
        prompts_list = ((replies.get(4) or {}).get("result") or {}).get("prompts") or []
        ok = (
            proc.returncode == 0
            and init_res.get("serverInfo", {}).get("name") == SERVER_KEY
            and len(tools_list) >= 34
        )
        stderr_tail = (proc.stderr.read() if proc.stderr else "")[-400:]
        return {
            "ok": ok,
            "version": init_res.get("serverInfo", {}).get("version", ""),
            "protocol_version": init_res.get("protocolVersion", ""),
            "tools": len(tools_list),
            "resources": len(res_list),
            "prompts": len(prompts_list),
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "stderr": stderr_tail if not ok else "",
        }
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m studio.mcp_installer",
        description="Install, test, or remove AI Music Studio MCP server across AI clients.",
    )
    parser.add_argument("--project", default=str(Path.home() / "Music" / "AI Music Studio"))
    parser.add_argument("--lang", choices=("en", "ru"), default="ru")
    parser.add_argument("--keychain", action="store_true")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p_in = sub.add_parser("install")
    p_in.add_argument("clients", nargs="*", help="Client IDs (claude_desktop, claude_code, cursor, windsurf, vscode) or empty for all detected.")
    p_rm = sub.add_parser("uninstall")
    p_rm.add_argument("clients", nargs="+")
    sub.add_parser("test")

    args = parser.parse_args(argv)
    if args.cmd == "status":
        print(json.dumps(status(args.project, args.lang, args.keychain), indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "install":
        res = install_clients(args.clients or None, args.project, args.lang, args.keychain)
        print(json.dumps({"ok": res["ok"], "installed": res["installed"], "errors": res["errors"], "shim": res["shim_path"]}, indent=2, ensure_ascii=False))
        return 0 if res["ok"] else 1
    if args.cmd == "uninstall":
        res = uninstall_clients(args.clients, args.project, args.lang, args.keychain)
        print(json.dumps({"ok": res["ok"], "removed": res["removed"], "errors": res["errors"]}, indent=2, ensure_ascii=False))
        return 0 if res["ok"] else 1
    if args.cmd == "test":
        res = self_test(args.project, args.lang)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res["ok"] else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
