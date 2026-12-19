#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BPSS_DIR="$SCRIPT_DIR"
VENV_PYTHON="$BPSS_DIR/.venv/bin/python"

usage() {
    cat <<'EOF'
Usage: run.sh

Verifies the frozen uv environment and Linux dependencies, then launches BPSS.
If Qt fails to load its platform plugin, the launcher retries once with
QT_QPA_PLATFORM=xcb.
EOF
}

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
    usage
    exit 0
fi

find_uv() {
    if command -v uv >/dev/null 2>&1; then
        command -v uv
        return 0
    fi
    if [ -x "$HOME/.local/bin/uv" ]; then
        printf '%s\n' "$HOME/.local/bin/uv"
        return 0
    fi
    return 1
}

if ! UV_BIN="$(find_uv)"; then
    echo "error: uv is required but was not found on PATH or at ~/.local/bin/uv." >&2
    echo "Install uv with: curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
    exit 1
fi

echo "==> Syncing frozen Python environment"
( cd "$BPSS_DIR" && "$UV_BIN" sync --frozen )

if [ ! -x "$VENV_PYTHON" ]; then
    echo "error: $VENV_PYTHON was not created by uv sync." >&2
    exit 1
fi

echo "==> Checking Linux dependencies"
if ! "$BPSS_DIR/scripts/check-linux.sh"; then
    echo
    echo "error: dependency checks failed; fix the reported items or run scripts/setup-linux.sh." >&2
    exit 1
fi

LOG_FILE="$(mktemp)"
trap 'rm -f "$LOG_FILE"' EXIT

echo "==> Starting BPSS"
set +e
( cd "$BPSS_DIR" && "$VENV_PYTHON" BPSS.py "$@" ) 2> >(tee "$LOG_FILE" >&2)
STATUS=$?
set -e

if [ "$STATUS" -ne 0 ] && [ -z "${QT_QPA_PLATFORM:-}" ] && grep -qiE 'could not load the qt platform plugin|no qt platform plugin|platform plugin|xcb' "$LOG_FILE"; then
    echo "==> Qt platform plugin failed; retrying with QT_QPA_PLATFORM=xcb" >&2
    set +e
    ( cd "$BPSS_DIR" && QT_QPA_PLATFORM=xcb "$VENV_PYTHON" BPSS.py "$@" )
    STATUS=$?
    set -e
fi

exit "$STATUS"
