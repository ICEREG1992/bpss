#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BPSS_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
WORKSPACE_DIR="$(cd -- "$BPSS_DIR/.." && pwd)"

NO_SUDO=0
CHECK_ONLY=0

usage() {
    cat <<'EOF'
Usage: setup-linux.sh [--no-sudo] [--check-only]

Sets up the non-root parts of the BPSS Linux environment:
  - ensures uv and the pinned Python 3.12 interpreter are available
  - runs uv sync --frozen to create/update .venv
  - creates user XDG state directories
  - detects missing system tools, shows the exact Debian/Arch install
    command, and runs it with sudo only after interactive confirmation
  - finishes by running scripts/check-linux.sh

Options:
  --no-sudo     never prompt for or run sudo; print system commands instead
  --check-only  only run the dependency checker
  -h, --help    show this help
EOF
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --no-sudo)
            NO_SUDO=1
            ;;
        --check-only)
            CHECK_ONLY=1
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "error: unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
    shift
done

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

find_python3() {
    if command -v python3 >/dev/null 2>&1; then
        command -v python3
        return 0
    fi
    return 1
}

detect_distro() {
    DISTRO_ID=""
    DISTRO_LIKE=""
    if [ -r /etc/os-release ]; then
        while IFS='=' read -r key value; do
            value="${value%\"}"
            value="${value#\"}"
            case "$key" in
                ID) DISTRO_ID="$value" ;;
                ID_LIKE) DISTRO_LIKE="$value" ;;
            esac
        done < /etc/os-release
    fi
    case " $DISTRO_ID $DISTRO_LIKE " in
        *" debian "*|*" ubuntu "*|*" linuxmint "*|*" pop "*) DISTRO="debian" ;;
        *" arch "*|*" manjaro "*|*" endeavouros "*) DISTRO="arch" ;;
        *) DISTRO="unknown" ;;
    esac
}

sx_is_32bit() {
    local sx_path="$1"
    local py
    py="$(find_python3 || true)"
    if [ -z "$py" ] || [ -z "$sx_path" ]; then
        return 1
    fi
    "$py" - "$sx_path" <<'PY'
import struct
import sys

try:
    data = open(sys.argv[1], "rb").read(4096)
except OSError:
    sys.exit(1)
if len(data) < 0x40 or data[:2] != b"MZ":
    sys.exit(1)
off = struct.unpack_from("<I", data, 0x3C)[0]
if off + 6 > len(data) or data[off:off + 4] != b"PE\x00\x00":
    sys.exit(1)
machine = struct.unpack_from("<H", data, off + 4)[0]
sys.exit(0 if machine == 0x014C else 1)
PY
}

locate_sx() {
    local candidate
    for candidate in "${BPSS_SX_PATH:-}" "$BPSS_DIR/sx.exe" "$BPSS_DIR/bin/sx.exe" "$WORKSPACE_DIR/sx.exe"; do
        if [ -n "$candidate" ] && [ -f "$candidate" ]; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    return 1
}

qt6_available() {
    local pattern
    for pattern in /usr/lib/*/cmake/Qt6/Qt6Config.cmake /usr/lib/cmake/Qt6/Qt6Config.cmake /usr/lib64/cmake/Qt6/Qt6Config.cmake; do
        if [ -f "$pattern" ]; then
            return 0
        fi
    done
    return 1
}

confirm_and_run() {
    local description="$1"
    local command="$2"
    echo
    echo "$description"
    echo "  $command"
    if [ "$NO_SUDO" -eq 1 ]; then
        echo "Skipping (--no-sudo). Run the command above manually if needed."
        return 0
    fi
    if [ ! -t 0 ]; then
        echo "Not running the command because stdin is not interactive."
        echo "Re-run this script in a terminal or run the command above manually."
        return 0
    fi
    local answer=""
    read -r -p "Run this command now? [y/N] " answer
    case "$answer" in
        y|Y|yes|YES)
            bash -c "$command"
            ;;
        *)
            echo "Skipped. Run the command above manually if needed."
            ;;
    esac
}

if [ "$CHECK_ONLY" -eq 1 ]; then
    exec "$SCRIPT_DIR/check-linux.sh" "$@"
fi

if ! UV_BIN="$(find_uv)"; then
    echo "error: uv is required but was not found on PATH or at ~/.local/bin/uv." >&2
    echo "Install uv with:" >&2
    echo "  curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
    echo "or install your distribution's uv package, then re-run this script." >&2
    exit 1
fi

echo "==> Using uv: $UV_BIN"
"$UV_BIN" --version

echo "==> Ensuring uv-managed Python 3.12 is installed"
if ! "$UV_BIN" python find 3.12 >/dev/null 2>&1; then
    "$UV_BIN" python install 3.12
else
    "$UV_BIN" python find 3.12
fi

echo "==> Syncing frozen Python environment"
( cd "$BPSS_DIR" && "$UV_BIN" sync --frozen )

echo "==> Ensuring XDG state directories exist"
CONFIG_BASE="${XDG_CONFIG_HOME:-$HOME/.config}"
DATA_BASE="${XDG_DATA_HOME:-$HOME/.local/share}"
CACHE_BASE="${XDG_CACHE_HOME:-$HOME/.cache}"
for dir in "$CONFIG_BASE/bpss" "$DATA_BASE/bpss" "$CACHE_BASE/bpss"; do
    if ! mkdir -p "$dir" 2>/dev/null; then
        echo "warning: could not create $dir (the dependency check will report this)" >&2
    fi
done

detect_distro
echo "==> Checking system tools (detected distro family: $DISTRO)"

DEBIAN_PKGS=()
ARCH_PKGS=()
if ! command -v ffmpeg >/dev/null 2>&1; then
    DEBIAN_PKGS+=(ffmpeg)
    ARCH_PKGS+=(ffmpeg)
fi
if ! command -v wine >/dev/null 2>&1 && ! command -v wine64 >/dev/null 2>&1; then
    DEBIAN_PKGS+=(wine wine64)
    ARCH_PKGS+=(wine)
fi
for tool in wineboot winepath wineserver; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        case " ${DEBIAN_PKGS[*]-} " in
            *" wine "*) ;;
            *) DEBIAN_PKGS+=(wine) ;;
        esac
        case " ${ARCH_PKGS[*]-} " in
            *" wine "*) ;;
            *) ARCH_PKGS+=(wine) ;;
        esac
    fi
done
if ! command -v cmake >/dev/null 2>&1; then
    DEBIAN_PKGS+=(cmake)
    ARCH_PKGS+=(cmake)
fi
if ! command -v g++ >/dev/null 2>&1; then
    DEBIAN_PKGS+=(g++)
    ARCH_PKGS+=(base-devel)
fi
if ! command -v make >/dev/null 2>&1; then
    DEBIAN_PKGS+=(make)
    case " ${ARCH_PKGS[*]-} " in
        *" base-devel "*) ;;
        *) ARCH_PKGS+=(base-devel) ;;
    esac
fi
if ! qt6_available; then
    DEBIAN_PKGS+=(qt6-base-dev)
    ARCH_PKGS+=(qt6-base)
fi

if [ "${#DEBIAN_PKGS[@]}" -gt 0 ] || [ "${#ARCH_PKGS[@]}" -gt 0 ]; then
    if [ "$DISTRO" = "debian" ] && [ "${#DEBIAN_PKGS[@]}" -gt 0 ]; then
        confirm_and_run "Install missing system packages (Debian/Ubuntu):" "sudo apt update && sudo apt install -y ${DEBIAN_PKGS[*]}"
    elif [ "$DISTRO" = "arch" ] && [ "${#ARCH_PKGS[@]}" -gt 0 ]; then
        confirm_and_run "Install missing system packages (Arch):" "sudo pacman -S --needed ${ARCH_PKGS[*]}"
    else
        echo
        echo "Missing system packages/tools were detected."
        echo "  Debian/Ubuntu: sudo apt install -y ${DEBIAN_PKGS[*]-}"
        echo "  Arch:          sudo pacman -S --needed ${ARCH_PKGS[*]-}"
    fi
else
    echo "All required system tools appear to be installed."
fi

SX_PATH="$(locate_sx || true)"
if [ -n "$SX_PATH" ] && sx_is_32bit "$SX_PATH"; then
    echo
    echo "Detected 32-bit sx.exe ($SX_PATH); Wine needs 32-bit support."
    if [ "$DISTRO" = "debian" ]; then
        if command -v dpkg >/dev/null 2>&1 && dpkg --print-foreign-architectures 2>/dev/null | grep -qx i386; then
            if ! dpkg -s wine32:i386 >/dev/null 2>&1; then
                confirm_and_run "Install 32-bit Wine support (Debian/Ubuntu):" "sudo apt update && sudo apt install -y wine32:i386"
            fi
        else
            confirm_and_run "Enable i386 and install 32-bit Wine support (Debian/Ubuntu):" "sudo dpkg --add-architecture i386 && sudo apt update && sudo apt install -y wine32:i386"
        fi
    elif [ "$DISTRO" = "arch" ]; then
        echo "Arch: enable the multilib repository in /etc/pacman.conf and install 32-bit Wine support if needed."
    else
        echo "Debian/Ubuntu: sudo dpkg --add-architecture i386 && sudo apt update && sudo apt install -y wine32:i386"
        echo "Arch: enable multilib and install 32-bit Wine support if needed."
    fi
fi

echo
echo "==> Running dependency checker"
if "$SCRIPT_DIR/check-linux.sh"; then
    echo
    echo "Setup complete: all required dependencies passed the check."
else
    echo
    echo "Setup finished with unmet dependencies; see the check output above." >&2
    echo "Build native YAP with YAP/README.md instructions if it is missing, then re-run this script." >&2
    exit 1
fi
