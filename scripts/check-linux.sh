#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

if command -v python3 >/dev/null 2>&1; then
    PYTHON="$(command -v python3)"
elif [ -x "$SCRIPT_DIR/../.venv/bin/python" ]; then
    PYTHON="$SCRIPT_DIR/../.venv/bin/python"
else
    echo "error: python3 is required to run the dependency checker." >&2
    echo "Install Python 3 (Debian/Ubuntu: sudo apt install python3; Arch: sudo pacman -S python)." >&2
    exit 1
fi

exec "$PYTHON" "$SCRIPT_DIR/check_deps.py" "$@"
