#!/usr/bin/env python3
"""AI Music Studio — MCP stdio server entry point.

Usage:
    python studio_mcp.py [--root ~/Music/AI\\ Music\\ Studio] [--lang ru|en] [--keychain]
    python -m studio.mcp_server
"""
from __future__ import annotations

import sys

from studio.mcp_server import main

if __name__ == "__main__":
    sys.exit(main())
