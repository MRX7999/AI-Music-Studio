"""End-to-end integration & unit tests for the AI Music Studio MCP stdio server."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import pytest

from studio import __version__
from studio.mcp_server import MCPServer, PROMPTS, STATIC_RESOURCES, TOOL_DEFS

ROOT_DIR = Path(__file__).resolve().parent.parent


class MCPClient:
    """Minimal stdio JSON-RPC 2.0 test client driving `python -m studio.mcp_server`."""

    def __init__(self, project_root: Path):
        env = dict(os.environ)
        env["AMS_LANG"] = "en"
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "studio.mcp_server", "--root", str(project_root), "--lang", "en"],
            cwd=str(ROOT_DIR),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=env,
        )
        self._next_id = 1
        self.notifications: list[dict] = []

    def send(self, obj: dict) -> None:
        self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict | None = None, *, req_id=None) -> dict:
        if req_id is None:
            req_id = self._next_id
            self._next_id += 1
        msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)
        while True:
            line = self.proc.stdout.readline()
            assert line, f"MCP server exited prematurely. stderr={self.proc.stderr.read()}"
            data = json.loads(line)  # asserts stdout purity: every line MUST be valid JSON-RPC
            assert data.get("jsonrpc") == "2.0"
            if "id" not in data:
                self.notifications.append(data)
                continue
            if data["id"] == req_id:
                return data

    def notify(self, method: str, params: dict | None = None) -> None:
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)

    def call_tool(self, name: str, arguments: dict | None = None, *, progress_token=None) -> dict:
        params: dict = {"name": name, "arguments": arguments or {}}
        if progress_token is not None:
            params["_meta"] = {"progressToken": progress_token}
        resp = self.request("tools/call", params)
        assert "result" in resp, f"Unexpected JSON-RPC error: {resp}"
        return resp["result"]

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        self.proc.wait(timeout=10)


@pytest.fixture
def mcp_client(tmp_path):
    c = MCPClient(tmp_path / "studio-root")
    yield c, tmp_path / "studio-root"
    c.close()


def test_mcp_protocol_lifecycle_catalog_and_discover(mcp_client):
    c, _ = mcp_client

    # Initialize (2025-11-25)
    init = c.request("initialize", {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "1.0"},
    })
    res = init["result"]
    assert res["protocolVersion"] == "2025-11-25"
    assert res["serverInfo"]["name"] == "ai-music-studio"
    assert res["serverInfo"]["version"] == __version__
    assert "tools" in res["capabilities"] and "resources" in res["capabilities"] and "prompts" in res["capabilities"]

    c.notify("notifications/initialized")
    assert c.request("ping")["result"] == {}
    assert c.request("logging/setLevel", {"level": "warning"})["result"] == {}

    # 2026-07-28 forward-compatible discovery
    disc = c.request("server/discover")["result"]
    assert disc["protocolVersion"] == "2026-07-28"
    assert disc["serverInfo"]["name"] == "ai-music-studio"

    # Tools list: deterministic, annotated, complete
    tools = c.request("tools/list")["result"]["tools"]
    assert len(tools) == len(TOOL_DEFS) == 37
    for t in tools:
        assert t["inputSchema"]["type"] == "object"
        assert "annotations" in t
    # Confirm publish_submit carries explicit destructive + openWorld safety hints
    pub = next(t for t in tools if t["name"] == "publish_submit")
    assert pub["annotations"]["destructiveHint"] is True
    assert pub["annotations"]["openWorldHint"] is True

    # Resources & templates & prompts
    resources = c.request("resources/list")["result"]["resources"]
    assert len(resources) == len(STATIC_RESOURCES)
    templates = c.request("resources/templates/list")["result"]["resourceTemplates"]
    assert len(templates) == 2
    prompts = c.request("prompts/list")["result"]["prompts"]
    assert len(prompts) == len(PROMPTS)
    got = c.request("prompts/get", {
        "name": "produce_track_end_to_end",
        "arguments": {"idea": "dark synthwave ballad", "engine": "demo", "target_lufs": "-12"},
    })["result"]
    assert "dark synthwave ballad" in got["messages"][0]["content"]["text"]


def test_mcp_full_end_to_end_music_production_and_release_workflow(mcp_client):
    c, root = mcp_client
    c.request("initialize", {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    c.notify("notifications/initialized")

    # 1. Inspect catalog, doctor, and config
    info = c.call_tool("studio_info")["structuredContent"]
    assert info["version"] == __version__
    assert info["project_root"] == str(root)
    assert "studio_a" in {s["id"] for s in info["scenes"]}
    assert "ultra-low" in info["humanize_presets"]

    doc = c.call_tool("studio_doctor")["structuredContent"]
    assert doc["detectors"]["fakeprint"] is True
    assert doc["engines"]["demo"]["ok"] is True

    cfg = c.call_tool("studio_config", {"lang": "en"})["structuredContent"]
    assert cfg["ok"] is True and cfg["project_root"] == str(root)

    # 2. Generate a real track with demo engine + streaming progress notifications
    c.notifications.clear()
    gen_res = c.call_tool(
        "music_generate",
        {"engine": "demo", "title": "MCP Song", "duration": 6, "seed": 7, "style": "indie pop"},
        progress_token="gen-1",
    )
    assert gen_res["isError"] is False
    tracks = gen_res["structuredContent"]["tracks"]
    assert len(tracks) == 1
    song_path = tracks[0]["path"]
    assert Path(song_path).exists()
    prog_msgs = [n for n in c.notifications if n.get("method") == "notifications/progress"]
    assert len(prog_msgs) >= 1 and prog_msgs[0]["params"]["progressToken"] == "gen-1"

    # 3. Audio & spectrum analysis
    an = c.call_tool("audio_analyze", {"path": song_path, "points": 50})["structuredContent"]
    assert an["duration"] > 5.0 and "lufs" in an and "true_peak_db" in an
    sp = c.call_tool("audio_spectrum", {"path": song_path})["structuredContent"]
    assert "cutoff_hz" in sp

    # 4. Open into virtual acoustic studio session & inspect 3D geometry
    sess = c.call_tool("session_create_or_open", {"path": song_path, "scene": "studio_a"})["structuredContent"]
    sess_path = sess["path"]
    assert Path(sess_path).exists() and sess["channel_count"] >= 2

    insp = c.call_tool("session_inspect", {"session_path": sess_path})["structuredContent"]
    assert insp["geometry"]["room"]["width"] > 0

    # 5. Modify room, batch-update channels, manage channels, and tune master bus
    rm = c.call_tool("session_update_room", {
        "session_path": sess_path, "scene": "club", "rt60_scale": 1.1, "hf_damping": 0.9,
    })["structuredContent"]
    assert rm["scene"] == "club"

    first_ch_id = rm["channels"][0]["id"]
    upd = c.call_tool("session_update_channel", {
        "session_path": sess_path,
        "updates": [
            {"channel": first_ch_id, "params": {"gain_db": 1.5, "eq_high_db": 1.0, "hpf_hz": 60}},
        ],
    })["structuredContent"]
    assert first_ch_id in upd["updated_channels"]
    assert next(ch for ch in upd["channels"] if ch["id"] == first_ch_id)["gain_db"] == 1.5

    # Unknown channel field returns clean isError=True (not crash!)
    bad_ch = c.call_tool("session_update_channel", {
        "session_path": sess_path, "channel": first_ch_id, "params": {"nonexistent_knob": 5},
    })
    assert bad_ch["isError"] is True

    # Duplicate then remove channel
    dup = c.call_tool("session_manage_channels", {
        "session_path": sess_path, "action": "duplicate", "channel": first_ch_id,
    })["structuredContent"]
    assert dup["channel_count"] == rm["channel_count"] + 1
    dup_id = next(ch["id"] for ch in dup["channels"] if ch["id"] not in {x["id"] for x in rm["channels"]})
    rem = c.call_tool("session_manage_channels", {
        "session_path": sess_path, "action": "remove", "channel": dup_id,
    })["structuredContent"]
    assert rem["channel_count"] == rm["channel_count"]

    mst = c.call_tool("session_update_master", {
        "session_path": sess_path,
        "recording": {"target_lufs": -14.0, "ceiling_db": -1.0, "output_format": "wav", "bit_depth": 24},
        "meta": {"artist": "AI Producer", "album": "MCP Sessions"},
    })["structuredContent"]
    assert mst["session"]["recording"]["target_lufs"] == -14.0
    assert mst["session"]["meta"]["artist"] == "AI Producer"

    # 6. Preview render & final master render
    prev = c.call_tool("render_preview", {
        "session_path": sess_path, "start_s": 0.0, "duration_s": 3.0,
    })["structuredContent"]
    assert Path(prev["path"]).exists() and "report" in prev

    fin = c.call_tool("render_final", {
        "session_path": sess_path, "duration_s": 4.0,
    })["structuredContent"]
    master_wav = fin["path"]
    assert Path(master_wav).exists() and Path(fin["report_path"]).exists()

    # 7. Create release & run multi-step release pipeline
    rel = c.call_tool("release_create", {
        "source": master_wav, "title": "MCP Song", "artist": "AI Producer",
        "meta": {"genre": "Indie", "mood": "Dreamy"},
    })["structuredContent"]
    rid = rel["id"]

    rel = c.call_tool("release_update", {
        "id": rid, "lyrics_text": "[Verse]\nHello MCP world\n", "meta": {"explicit": False},
    })["structuredContent"]
    assert "Hello MCP world" in rel["lyrics_text"]

    # Run cover + humanize + detect(empty -> skipped) + detect(fakeprint) + package in one batch!
    rel = c.call_tool("release_run_step", {
        "id": rid,
        "steps": [
            {"step": "cover", "options": {"backend": "builtin", "seed": 42}},
            {"step": "humanize", "options": {"preset": "ultra-low", "seed": 42}},
            {"step": "detect", "options": {"detectors": []}},
            {"step": "detect", "options": {"detectors": ["fakeprint"]}},
            {"step": "package", "options": {"format": "wav"}},
        ],
    }, progress_token="rel-1")["structuredContent"]
    assert rel["ready"]["cover"] is True
    assert rel["ready"]["humanize"] is True
    assert rel["ready"]["detect"] is True
    assert rel["ready"]["package"] is True
    assert "fakeprint" in rel["ai_report"]["results"]

    # 8. Publish safety gates
    blocked = c.call_tool("publish_submit", {
        "id": rid, "services": {"package": {}}, "confirmed": False,
    })
    assert blocked["isError"] is True
    assert "confirmation" in blocked["content"][0]["text"].lower()

    blocked_pub = c.call_tool("publish_submit", {
        "id": rid, "services": {"youtube": {"privacy": "public"}}, "confirmed": True, "confirm_public": False,
    })
    assert blocked_pub["isError"] is True
    assert "public" in blocked_pub["content"][0]["text"].lower()

    ok_pkg = c.call_tool("publish_submit", {
        "id": rid, "services": {"package": {}}, "confirmed": True,
    })
    assert ok_pkg["isError"] is False
    assert ok_pkg["structuredContent"]["jobs"][0]["status"] == "done"

    q = c.call_tool("publish_queue", {"action": "list"})["structuredContent"]
    assert len(q["jobs"]) == 1

    # 9. MCP Resources read (static + templated)
    for uri in (
        "studio://catalog",
        "studio://library",
        "studio://releases",
        "studio://queue",
        f"studio://release/{rid}",
        f"studio://session/{urllib.parse.quote(sess_path, safe='')}",
    ):
        r = c.request("resources/read", {"uri": uri})["result"]
        parsed = json.loads(r["contents"][0]["text"])
        assert isinstance(parsed, dict)


def test_mcp_youtube_auth_never_leaks_refresh_token(tmp_path, monkeypatch):
    srv = MCPServer(io.StringIO(), project_root=tmp_path)
    monkeypatch.setattr(
        srv.engine, "m_youtube_auth_wait",
        lambda p, progress=None, cancel=None: {
            "refresh_token": "SUPER_SECRET_REFRESH_TOKEN",
            "channel": {"title": "My Channel"},
        },
    )
    out = srv.call_tool("youtube_auth", {"action": "wait", "auth_id": "abc"})
    serialized = json.dumps(out)
    assert "SUPER_SECRET_REFRESH_TOKEN" not in serialized
    assert out["refresh_token_saved_in_session"] is True
    assert out["channel"]["title"] == "My Channel"


def test_mcp_cancellation_aborts_inflight_tool_without_blocking_ping(tmp_path):
    buf = io.StringIO()
    srv = MCPServer(buf, project_root=tmp_path, workers=2)
    started = __import__("threading").Event()

    def slow_tool(a, progress=None, cancel=None):
        started.set()
        for _ in range(100):
            if cancel and cancel():
                raise RuntimeError("Cancelled")
            time.sleep(0.02)
        return {"ok": True}

    srv._tool_studio_info = slow_tool
    srv.handle_message({
        "jsonrpc": "2.0", "id": 10, "method": "tools/call",
        "params": {"name": "studio_info", "arguments": {}},
    })
    assert started.wait(timeout=2)
    # Concurrent ping must answer immediately while slow tool runs
    srv.handle_message({"jsonrpc": "2.0", "id": 11, "method": "ping"})
    srv.handle_message({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 10}})
    srv._pool.shutdown(wait=True)

    lines = [json.loads(x) for x in buf.getvalue().splitlines() if x.strip()]
    by_id = {m["id"]: m for m in lines if "id" in m}
    assert by_id[11]["result"] == {}
    assert by_id[10]["result"]["isError"] is True
    assert "Cancelled" in by_id[10]["result"]["content"][0]["text"]
