#!/bin/bash
# Fresh macOS install. Run with --register to add the local server to Codex.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
if [[ "$(uname -s)" != Darwin ]] || ! xcrun --find swiftc >/dev/null || [[ ! -x /usr/bin/sandbox-exec ]]; then
  echo "Нужен Mac с Command Line Tools for Xcode и sandbox-exec." >&2
  exit 1
fi
for arg in "$@"; do
  case "$arg" in
    --register|--no-skill) ;;
    *) echo "bash install.sh [--register] [--no-skill]" >&2; exit 2 ;;
  esac
done
base="$HOME/.local/share/kad-arbitr-mcp"
py="$base/venv/bin/python"
if [[ -L "$base" || -L "$base/venv" || -L "$base/server" ]]; then
  echo "Путь установки содержит символическую ссылку." >&2
  exit 1
fi
mkdir -p "$base"
if [[ ! -x "$py" ]]; then
  if [[ -e "$base/venv" ]]; then
    echo "Уже существует неполное окружение $base/venv." >&2
    exit 1
  fi
  if command -v uv >/dev/null; then
    uv venv --python 3.12 "$base/venv"
  else
    python3.12 -m venv "$base/venv"
  fi
fi
"$py" -IB -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3,12) else "Требуется Python 3.12")'
if command -v uv >/dev/null; then
  uv pip install --only-binary :all: --python "$py" -r requirements.lock
else
  "$py" -IB -m pip install --only-binary :all: -r requirements.lock
fi
"$py" -IB tools/build_batch.py
"$py" -IB tools/install_batch.py "$@"
"$py" -IB tools/mcp_smoke.py "$base/server/kad_server.py"
