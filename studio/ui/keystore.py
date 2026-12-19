"""Хранение API-ключа: переменная окружения → Связка ключей macOS → только память сессии.

Ключ никогда не передаётся аргументом командной строки: в Keychain он пишется через
`security -i`, команда подаётся в stdin.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

SERVICE = "ai-music-studio"


def _has_keychain() -> bool:
    return sys.platform == "darwin" and shutil.which("security") is not None


def _valid_text(s: str, *, allow_space: bool = False) -> bool:
    """Reject empty strings and control characters (newlines/NUL could inject commands into `security -i`)."""
    if not isinstance(s, str) or not s:
        return False
    for ch in s:
        code = ord(ch)
        if code < 0x20 or code == 0x7F:
            return False
        if not allow_space and ch.isspace():
            return False
    return True


def _quote_security_arg(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def get_secret(account: str, env: str) -> tuple[str, str]:
    """→ (значение, источник)."""
    v = os.environ.get(env, "")
    if v:
        return v, f"переменная {env}"
    if _has_keychain() and _valid_text(account):
        r = subprocess.run(["security", "find-generic-password", "-s", SERVICE, "-a", account, "-w"],
                           capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip(), "Связка ключей macOS"
    return "", ""


def save_secret(account: str, value: str) -> bool:
    if not _has_keychain() or not _valid_text(account) or not _valid_text(value, allow_space=True):
        return False
    cmd = (f"add-generic-password -U -s {_quote_security_arg(SERVICE)} "
           f"-a {_quote_security_arg(account)} -w {_quote_security_arg(value)}\n")
    r = subprocess.run(["security", "-i"], input=cmd, capture_output=True, text=True)
    return r.returncode == 0


def delete_secret(account: str) -> bool:
    if not _has_keychain() or not _valid_text(account):
        return False
    r = subprocess.run(["security", "delete-generic-password", "-s", SERVICE, "-a", account],
                       capture_output=True, text=True)
    return r.returncode == 0
