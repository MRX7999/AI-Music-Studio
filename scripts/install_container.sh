#!/usr/bin/env bash
# One-click bootstrapper for AI Music Studio's isolated App Container + MCP installer.
#
# Usage:
#   ./scripts/install_container.sh                    # install essential preset + auto-configure MCP
#   ./scripts/install_container.sh --preset acestep   # install ACE-Step 1.5 (+ ffmpeg)
#   ./scripts/install_container.sh --preset full      # install all supported components
#   ./scripts/install_container.sh --no-mcp           # skip MCP client auto-configuration
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
PRESET="essential"
INSTALL_MCP=1
PROJECT_ROOT="${AMS_PROJECT_ROOT:-$HOME/Music/AI Music Studio}"
LANG_CODE="${AMS_LANG:-en}"

while [ $# -gt 0 ]; do
  case "$1" in
    --preset) PRESET="$2"; shift 2 ;;
    --project) PROJECT_ROOT="$2"; shift 2 ;;
    --lang) LANG_CODE="$2"; shift 2 ;;
    --no-mcp) INSTALL_MCP=0; shift ;;
    -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

PYTHON_BIN="${AMS_PYTHON:-}"
if [ -z "$PYTHON_BIN" ]; then
  if [ -x "$HOME/Library/Application Support/AI Music Studio/venv/bin/python3" ]; then
    PYTHON_BIN="$HOME/Library/Application Support/AI Music Studio/venv/bin/python3"
  else
    PYTHON_BIN="$(command -v python3)"
  fi
fi

echo "==> Python: $PYTHON_BIN"
echo "==> Installing isolated container preset: $PRESET"
PYTHONPATH="$ROOT" "$PYTHON_BIN" -m studio.container install --preset "$PRESET"

if [ "$INSTALL_MCP" -eq 1 ]; then
  echo "==> Configuring MCP server for detected AI clients"
  PYTHONPATH="$ROOT" "$PYTHON_BIN" -m studio.mcp_installer --project "$PROJECT_ROOT" --lang "$LANG_CODE" install
  echo "==> Verifying MCP server (stdio self-test)"
  PYTHONPATH="$ROOT" "$PYTHON_BIN" -m studio.mcp_installer --project "$PROJECT_ROOT" --lang "$LANG_CODE" test
fi

echo "==> Done! Container status:"
PYTHONPATH="$ROOT" "$PYTHON_BIN" -m studio.container status
