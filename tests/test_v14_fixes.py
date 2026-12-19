"""Regression tests for the 6 v1.4.0 security, reliability, and DSP fixes."""
from __future__ import annotations

import io
import json
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest
import requests
import soundfile as sf

import download_playlist
from studio import detect, humanize, loudness
from studio.engine_server import Server as EngineServer
from studio.generators import acestep
from studio.generators.base import GenerationRequest
from studio.publish import pipeline, release as rel_mod, youtube
from studio.ui import keystore

SR = 44100


def _make_wav(path: Path, dur: float = 2.0, amp: float = 0.5, sr: int = SR) -> Path:
    t = np.arange(int(dur * sr), dtype=np.float64) / sr
    sig = amp * (0.65 * np.sin(2 * np.pi * 220 * t) + 0.35 * np.sin(2 * np.pi * 660 * t))
    stereo = np.stack([sig, sig * 0.95], axis=1)
    sf.write(str(path), stereo, sr, subtype="FLOAT")
    return path


# --------------------------------------------------------------------------- Fix 1: empty detectors & local-only default

def test_detect_empty_list_skips_all_and_makes_zero_http_calls(tmp_path):
    wav = _make_wav(tmp_path / "track.wav")
    mock_sess = MagicMock()
    cloud_keys = {
        "SIGHTENGINE_API_USER": "u", "SIGHTENGINE_API_SECRET": "s",
        "ACRCLOUD_TOKEN": "t", "ACRCLOUD_CONTAINER_ID": "c",
    }
    rep = detect.check(wav, detectors=[], keys=cloud_keys, session=mock_sess)
    assert rep["verdict"] == "skipped"
    assert rep["results"] == {}
    assert rep["max_score"] is None
    assert rep["flagged_by"] == []
    assert rep["recommend_disclosure"] is True
    mock_sess.post.assert_not_called()
    mock_sess.get.assert_not_called()


def test_detect_none_defaults_to_local_only_never_cloud(tmp_path):
    wav = _make_wav(tmp_path / "track.wav")
    mock_sess = MagicMock()
    cloud_keys = {
        "SIGHTENGINE_API_USER": "u", "SIGHTENGINE_API_SECRET": "s",
        "ACRCLOUD_TOKEN": "t", "ACRCLOUD_CONTAINER_ID": "c",
    }
    rep = detect.check(wav, detectors=None, keys=cloud_keys, session=mock_sess)
    assert "fakeprint" in rep["results"]
    assert "sightengine" not in rep["results"]
    assert "acrcloud" not in rep["results"]
    mock_sess.post.assert_not_called()
    mock_sess.get.assert_not_called()


def test_pipeline_and_engine_preserve_empty_detectors_list(tmp_path, monkeypatch):
    wav = _make_wav(tmp_path / "master.wav")
    called_cloud = []

    def fail_if_called(*a, **kw):
        called_cloud.append((a, kw))
        raise AssertionError("Cloud detector must not be called when detectors=[]")

    monkeypatch.setattr(detect, "_sightengine", fail_if_called)
    monkeypatch.setattr(detect, "_acrcloud", fail_if_called)
    cloud_keys = {
        "SIGHTENGINE_API_USER": "u", "SIGHTENGINE_API_SECRET": "s",
        "ACRCLOUD_TOKEN": "t", "ACRCLOUD_CONTAINER_ID": "c",
    }

    root = tmp_path / "proj"
    rel = rel_mod.create(root, wav, title="T", artist="A")
    rel = pipeline.run_step(root, rel, "detect", {"detectors": []}, cloud_keys)
    assert rel.ai_report["verdict"] == "skipped"
    assert rel.ai_report["results"] == {}
    assert not called_cloud

    srv = EngineServer(out=io.StringIO(), lang="en")
    srv.secrets.update(cloud_keys)
    rep = srv.m_detect_check({"path": str(wav), "detectors": []})
    assert rep["verdict"] == "skipped"
    assert rep["results"] == {}
    assert not called_cloud


# --------------------------------------------------------------------------- Fix 2: humanize reversibility & summary

def test_humanize_atomic_failure_and_summary_preserves_refmaster(tmp_path, monkeypatch):
    wav = _make_wav(tmp_path / "src.wav", dur=3.0)
    ref = _make_wav(tmp_path / "ref.wav", dur=3.0, amp=0.7)
    root = tmp_path / "proj"
    rel = rel_mod.create(root, wav, title="T", artist="A")

    # Run refmaster first -> ready.refmaster is True
    rel = pipeline.run_step(root, rel, "refmaster", {"reference": str(ref)}, {})
    ref_master = rel.master
    assert Path(ref_master).name == "master_ref.wav"
    assert pipeline.summary(rel)["ready"]["refmaster"] is True

    # Run humanize twice -> refmaster stays True, humanize becomes True, input stays master_ref.wav
    rel = pipeline.run_step(root, rel, "humanize", {"preset": "ultra-low", "seed": 7}, {})
    first_bytes = Path(rel.master).read_bytes()
    s1 = pipeline.summary(rel)["ready"]
    assert s1["refmaster"] is True and s1["humanize"] is True
    assert rel.meta["humanize"]["input"] == ref_master

    rel = pipeline.run_step(root, rel, "humanize", {"preset": "low", "seed": 9}, {})
    second_bytes = Path(rel.master).read_bytes()
    assert second_bytes != first_bytes
    assert rel.meta["humanize"]["input"] == ref_master

    # Simulated failure mid-humanize must NOT corrupt master_humanized.wav or leave temp files
    def boom(*a, **kw):
        raise RuntimeError("simulated dsp failure")

    monkeypatch.setattr(humanize, "humanize", boom)
    with pytest.raises(RuntimeError, match="simulated dsp failure"):
        pipeline.run_step(root, rel, "humanize", {"preset": "medium", "seed": 1}, {})
    assert Path(rel.master).read_bytes() == second_bytes
    assert not list(rel.folder(root).glob(".master_humanized.*.tmp.wav"))

    # Restore returns master_ref.wav (the true pre-humanize master)
    rel = pipeline.run_step(root, rel, "humanize", {"restore": True}, {})
    assert rel.master == ref_master
    s2 = pipeline.summary(rel)["ready"]
    assert s2["refmaster"] is True and s2["humanize"] is False


# --------------------------------------------------------------------------- Fix 3: requirements & cover hardening

def test_requirements_versions_unified_and_patched():
    root = Path(__file__).resolve().parent.parent
    req = (root / "requirements.txt").read_text(encoding="utf-8")
    eng = (root / "requirements-engine.txt").read_text(encoding="utf-8")
    ml = (root / "requirements-ml.txt").read_text(encoding="utf-8")

    assert "requests==2.34.2" in req
    assert "requests==2.34.2" in eng
    assert "pillow==13.0.0" in req
    assert "librosa==0.11.0" in req
    assert "librosa==0.11.0" in eng
    assert "librosa==0.11.0" in ml
    assert "openai-whisper==20250625" in ml
    # Conflicting audiosr==0.0.7 must NOT be an active pip pin in requirements-ml.txt
    active_ml = [ln.strip() for ln in ml.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    assert not any(ln.startswith("audiosr==") for ln in active_ml)


def test_download_playlist_get_cover_hardening(monkeypatch):
    # Non-HTTP URLs rejected immediately
    assert download_playlist.get_cover("file:///etc/passwd") is None
    assert download_playlist.get_cover("") is None

    class _FakeResp:
        def __init__(self, chunks):
            self._chunks = chunks

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def raise_for_status(self):
            pass

        def iter_content(self, chunk_size=65536):
            yield from self._chunks

    # Oversized payload rejected
    monkeypatch.setattr(
        download_playlist.requests, "get",
        lambda *a, **kw: _FakeResp([b"A" * (1024 * 1024)] * 11),
    )
    assert download_playlist.get_cover("https://example.com/huge.jpg") is None

    # Disallowed / corrupt non-image bytes (e.g. PSD header "8BPS") rejected -> None (not raw bytes!)
    monkeypatch.setattr(
        download_playlist.requests, "get",
        lambda *a, **kw: _FakeResp([b"8BPS\x00\x01" + b"\x00" * 64]),
    )
    assert download_playlist.get_cover("https://example.com/evil.psd") is None

    # Valid tiny PNG accepted (and converted to JPEG if Pillow installed)
    if download_playlist.HAVE_PIL:
        buf = io.BytesIO()
        download_playlist.Image.new("RGB", (16, 16), (120, 40, 200)).save(buf, format="PNG")
        png_bytes = buf.getvalue()
        monkeypatch.setattr(
            download_playlist.requests, "get",
            lambda *a, **kw: _FakeResp([png_bytes]),
        )
        out = download_playlist.get_cover("https://example.com/ok.png")
        assert out is not None and out.startswith(b"\xff\xd8\xff")


# --------------------------------------------------------------------------- Fix 4: YouTube OAuth loopback & upload retry

def test_youtube_loopback_xss_escape_favicon_ignored_and_socket_closed():
    auth = youtube.LoopbackAuth("cid", "csec")
    auth.start()
    port = auth.server.server_port
    base = f"http://127.0.0.1:{port}"

    # 1. /favicon.ico returns 404 and does NOT poison handler.result
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(f"{base}/favicon.ico", timeout=3)
    assert exc.value.code == 404
    assert auth.handler.result == {}

    # 2. Root request without code/error returns 400 and does NOT poison handler.result
    with pytest.raises(urllib.error.HTTPError) as exc2:
        urllib.request.urlopen(f"{base}/?foo=bar", timeout=3)
    assert exc2.value.code == 400
    assert auth.handler.result == {}

    # 3. Error callback escapes HTML & includes CSP, and first result is immutable
    xss = "<script>alert(1)</script>"
    url = f"{base}/?error={urllib.parse.quote(xss)}&state={auth.state}"
    with urllib.request.urlopen(url, timeout=3) as resp:
        body = resp.read().decode("utf-8")
        csp = resp.headers.get("Content-Security-Policy", "")
    assert "<script>" not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "default-src 'none'" in csp

    with pytest.raises(youtube.YouTubeError, match="Authorization denied"):
        auth.wait(timeout=2)

    # Socket must be closed after wait()
    assert auth.server.fileno() == -1
    with pytest.raises(OSError):
        s = socket.create_connection(("127.0.0.1", port), timeout=0.5)
        s.close()


def test_youtube_loopback_closes_socket_on_timeout_and_cancel():
    # Timeout path
    a1 = youtube.LoopbackAuth("cid", "csec")
    a1.start()
    with pytest.raises(youtube.YouTubeError, match="timeout"):
        a1.wait(timeout=0.05)
    assert a1.server.fileno() == -1

    # Cancel path
    a2 = youtube.LoopbackAuth("cid", "csec")
    a2.start()
    flag = threading.Event()
    flag.set()
    with pytest.raises(youtube.YouTubeError, match="Cancelled"):
        a2.wait(timeout=5, cancel=flag.is_set)
    assert a2.server.fileno() == -1


def test_youtube_upload_recovers_from_status_probe_request_exception(tmp_path, monkeypatch):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"\x00" * 1024)
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    class _Resp:
        def __init__(self, status, data=None, headers=None):
            self.status_code = status
            self._data = data or {}
            self.headers = headers or {}
            self.text = json.dumps(self._data)

        def json(self):
            return self._data

    calls = []

    class _FakeSession:
        def post(self, url, **kw):
            if url == youtube.TOKEN_URL:
                return _Resp(200, {"access_token": "tok"})
            return _Resp(200, headers={"Location": "https://upload.example/resumable"})

        def put(self, url, headers=None, **kw):
            cr = (headers or {}).get("Content-Range", "")
            calls.append(cr)
            if len(calls) == 1:
                raise requests.ConnectionError("first chunk dropped")
            if len(calls) == 2:
                # Status probe ("bytes */1024") ALSO hits transient network error
                assert cr == "bytes */1024"
                raise requests.Timeout("status probe timed out")
            # Next retry succeeds!
            return _Resp(200, {"id": "vid123"})

    body = youtube.build_body("Title", "Desc", privacy="private")
    res = youtube.upload(video, body, "cid", "csec", "rtok", session=_FakeSession(), confirmed=True)
    assert res["video_id"] == "vid123"
    assert len(calls) == 3


# --------------------------------------------------------------------------- Fix 5: keystore injection & ACE-Step key leak

def test_keystore_blocks_newline_and_control_char_injection(monkeypatch):
    monkeypatch.setattr(keystore, "_has_keychain", lambda: True)
    ran = []

    def fake_run(cmd, **kw):
        ran.append((cmd, kw.get("input")))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)

    # Injection attempts MUST be rejected without invoking subprocess
    assert keystore.save_secret("acct", "secret\ndelete-generic-password -s other") is False
    assert keystore.save_secret("acct", "secret\r\nadd-generic-password -s x") is False
    assert keystore.save_secret("acct", "secret\x00null") is False
    assert keystore.save_secret("bad\nacct", "clean_value") is False
    assert keystore.save_secret("bad acct", "clean_value") is False
    assert keystore.delete_secret("bad\nacct") is False
    assert ran == []

    # Clean value succeeds with properly quoted arguments
    assert keystore.save_secret("gptunnel_key", 'sk-"quoted"\\val') is True
    assert len(ran) == 1
    assert ran[0][0] == ["security", "-i"]
    stdin_cmd = ran[0][1]
    assert stdin_cmd.count("\n") == 1
    assert '"ai-music-studio"' in stdin_cmd
    assert '"gptunnel_key"' in stdin_cmd
    assert r'"sk-\"quoted\"\\val"' in stdin_cmd


def test_acestep_strips_authorization_on_cross_origin_download(tmp_path, monkeypatch):
    eng = acestep.AceStepGenerator(base_url="http://127.0.0.1:8001", api_key="TOP_SECRET_KEY")

    def fake_post(path, payload):
        if path == "/release_task":
            return {"data": {"task_id": "t1"}}
        if path == "/query_result":
            return {
                "data": [{
                    "task_id": "t1",
                    "status": 1,
                    "result": json.dumps([
                        {"file": "/v1/audio?id=local", "status": 1},
                        {"file": "http://127.0.0.1:8001/v1/audio?id=same", "status": 1},
                        {"file": "https://evil-cdn.example.com/track.flac", "status": 1},
                        {"file": "http://127.0.0.1:9999/other-port.flac", "status": 1},
                    ]),
                }]
            }
        raise AssertionError(path)

    captured = []

    def fake_download(url, dst, headers=None, cancel=None):
        captured.append((url, headers))
        Path(dst).write_bytes(b"fLaC")

    monkeypatch.setattr(eng, "is_available", lambda: (True, "ok"))
    monkeypatch.setattr(eng, "_post", fake_post)
    monkeypatch.setattr(acestep, "download", fake_download)

    tracks = eng.generate(GenerationRequest(title="Test", style="pop"), tmp_path)
    assert len(tracks) == 4
    # Same-origin URLs receive Authorization header
    assert captured[0][1]["Authorization"] == "Bearer TOP_SECRET_KEY"
    assert captured[1][1]["Authorization"] == "Bearer TOP_SECRET_KEY"
    # Cross-origin URLs (different host/scheme or different port) MUST NOT receive API key
    assert captured[2][1] is None
    assert captured[3][1] is None


# --------------------------------------------------------------------------- Fix 6: humanize DSP peak, true-peak & determinism

def test_humanize_dsp_peak_preservation_true_peak_and_seed_determinism(tmp_path):
    # Quiet input (-8 dBFS = 0.4): must NOT be over-attenuated by stale peak_out
    quiet_src = _make_wav(tmp_path / "quiet.wav", dur=2.0, amp=0.4)
    q1 = tmp_path / "quiet_out1.wav"
    q2 = tmp_path / "quiet_out2.wav"
    humanize.humanize(quiet_src, q1, preset="low", seed=123, skip_stretch=True, verbose=False)
    humanize.humanize(quiet_src, q2, preset="low", seed=123, skip_stretch=True, verbose=False)
    # Bit-exact determinism (fixed global np.random.uniform in TPDF dither)
    assert q1.read_bytes() == q2.read_bytes()

    y_in, _ = sf.read(str(quiet_src), always_2d=True)
    y_out, sr = sf.read(str(q1), always_2d=True)
    peak_in = float(np.max(np.abs(y_in)))
    peak_out = float(np.max(np.abs(y_out)))
    # Output peak should stay very close to 0.99 * peak_in (within 0.5 dB), never crushed by stale peak_out
    assert abs(20 * np.log10((peak_out + 1e-12) / (peak_in * 0.99))) < 0.5

    # Hot input (near 0 dBFS = 0.99): 4x oversampled true peak must stay cleanly limited <= -0.2 dBTP
    hot_src = _make_wav(tmp_path / "hot.wav", dur=2.0, amp=0.99)
    h_out = tmp_path / "hot_out.wav"
    humanize.humanize(hot_src, h_out, preset="medium", seed=77, skip_stretch=True, verbose=False)
    yh, sr_h = sf.read(str(h_out), always_2d=True)
    tp_db = loudness.true_peak_db(yh.T)
    assert tp_db <= -0.2, f"Expected true peak <= -0.2 dBTP, got {tp_db:.2f} dBTP"
