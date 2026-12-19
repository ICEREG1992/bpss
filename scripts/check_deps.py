#!/usr/bin/env python3
"""Read-only Linux dependency checker for BPSS.

This script intentionally uses only the Python standard library so it can run
before the uv-managed virtual environment exists.  It never installs packages,
creates directories, or initializes a Wine prefix; it only inspects the system
and reports actionable results.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Sequence


SCRIPT_DIR = Path(__file__).resolve().parent
BPSS_DIR = SCRIPT_DIR.parent
WORKSPACE_DIR = BPSS_DIR.parent
VENV_PYTHON = BPSS_DIR / ".venv" / "bin" / "python"

UV_INSTALL_HINT = (
    "Install uv: curl -LsSf https://astral.sh/uv/install.sh | sh "
    "(or use your distribution's uv package if available)."
)


@dataclass
class CheckResult:
    name: str
    status: str
    detail: str
    required: bool = True
    hint: str | None = None


def _distro_info() -> tuple[str, str]:
    ids = ""
    like = ""
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if line.startswith("ID="):
                ids = line.split("=", 1)[1].strip().strip('"').lower()
            elif line.startswith("ID_LIKE="):
                like = line.split("=", 1)[1].strip().strip('"').lower()
    except OSError:
        pass
    return ids, like


def _is_debian_family() -> bool:
    ids, like = _distro_info()
    return ids in {"debian", "ubuntu", "linuxmint", "pop"} or "debian" in like or "ubuntu" in like


def _is_arch_family() -> bool:
    ids, like = _distro_info()
    return ids in {"arch", "manjaro", "endeavouros"} or "arch" in like


def _package_hint(debian_packages: str, arch_packages: str) -> str:
    if _is_arch_family():
        return f"Arch: sudo pacman -S {arch_packages}"
    if _is_debian_family() or not (_distro_info()[0]):
        return f"Debian/Ubuntu: sudo apt install {debian_packages}"
    return f"Debian/Ubuntu: sudo apt install {debian_packages}; Arch: sudo pacman -S {arch_packages}"


def _runtime_qt_hint() -> str:
    return _package_hint(
        "libgl1 libxkbcommon-x11-0 libxcb-xinerama0 libegl1",
        "libgl libxkbcommon-x11 libxcb",
    )


def _run(
    command: Sequence[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 20.0,
) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            list(command),
            cwd=str(cwd) if cwd else None,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _tail(text: str, limit: int = 240) -> str:
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return "..." + text[-limit:]


def xdg_base(env_var: str, default_relative: str) -> Path:
    """Resolve an XDG base directory, ignoring unset or relative values."""
    value = os.environ.get(env_var, "")
    if value and os.path.isabs(value):
        return Path(value)
    return Path.home() / default_relative


def default_wineprefix() -> Path:
    override = os.environ.get("BPSS_WINEPREFIX", "")
    if override:
        path = Path(override).expanduser()
        if path.is_absolute():
            return path
    return xdg_base("XDG_DATA_HOME", ".local/share") / "bpss" / "wineprefix"


def _nearest_existing(path: Path) -> Path | None:
    current = path
    while True:
        if current.exists():
            return current
        if current.parent == current:
            return None
        current = current.parent


def _writable_location(path: Path) -> tuple[bool, str]:
    existing = _nearest_existing(path)
    if existing is None:
        return False, f"{path} has no existing parent directory"
    if not existing.is_dir():
        return False, f"{existing} is not a directory"
    if not os.access(existing, os.W_OK | os.X_OK):
        return False, f"{existing} is not writable by {os.environ.get('USER', 'current user')}"
    return True, f"{path} (checked {existing})"


def parse_pe_arch(data: bytes) -> str | None:
    """Return 'x64', 'x86', or None from a PE image header."""
    if len(data) < 0x40 or data[:2] != b"MZ":
        return None
    (e_lfanew,) = struct.unpack_from("<I", data, 0x3C)
    if e_lfanew + 6 > len(data):
        return None
    if data[e_lfanew : e_lfanew + 4] != b"PE\x00\x00":
        return None
    (machine,) = struct.unpack_from("<H", data, e_lfanew + 4)
    if machine == 0x8664:
        return "x64"
    if machine == 0x014C:
        return "x86"
    return None


def find_first_existing(candidates: Sequence[Path]) -> Path | None:
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def find_uv() -> str | None:
    found = shutil.which("uv")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / "uv"
    if fallback.is_file() and os.access(fallback, os.X_OK):
        return str(fallback)
    return None


def overall_ok(results: Sequence[CheckResult]) -> bool:
    return not any(r.required and r.status == "FAIL" for r in results)


def check_uv() -> tuple[CheckResult, str | None]:
    uv_path = find_uv()
    if not uv_path:
        return (
            CheckResult(
                "uv",
                "FAIL",
                "uv executable not found on PATH or at ~/.local/bin/uv",
                hint=UV_INSTALL_HINT,
            ),
            None,
        )
    proc = _run([uv_path, "--version"], timeout=10)
    if proc and proc.returncode == 0:
        return CheckResult("uv", "PASS", f"{_tail(proc.stdout or proc.stderr)} ({uv_path})"), uv_path
    return (
        CheckResult("uv", "FAIL", f"could not run {uv_path} --version", hint=UV_INSTALL_HINT),
        uv_path,
    )


def check_python_312(uv_path: str | None) -> CheckResult:
    if not uv_path:
        return CheckResult("Python 3.12", "SKIP", "uv is unavailable", required=True)
    proc = _run([uv_path, "python", "find", "3.12"], cwd=BPSS_DIR, timeout=20)
    if proc and proc.returncode == 0 and proc.stdout.strip():
        return CheckResult("Python 3.12", "PASS", proc.stdout.strip())
    message = _tail(proc.stderr if proc else "uv python find failed")
    return CheckResult(
        "Python 3.12",
        "FAIL",
        f"uv-managed Python 3.12 is not available ({message})",
        hint="Run: uv python install 3.12 (inside bpss/)",
    )


def check_lock(uv_path: str | None) -> CheckResult:
    if not uv_path:
        return CheckResult("uv.lock", "SKIP", "uv is unavailable", required=True)
    if not (BPSS_DIR / "uv.lock").is_file():
        return CheckResult("uv.lock", "FAIL", "uv.lock is missing from the project directory")
    proc = _run([uv_path, "lock", "--check"], cwd=BPSS_DIR, timeout=30)
    if proc and proc.returncode == 0:
        return CheckResult("uv.lock", "PASS", "uv.lock is up to date")
    return CheckResult(
        "uv.lock",
        "FAIL",
        f"uv.lock is out of date or invalid ({_tail((proc.stderr or proc.stdout) if proc else '')})",
        hint="Run: uv lock",
    )


def check_venv(uv_path: str | None) -> tuple[list[CheckResult], bool]:
    results: list[CheckResult] = []
    if not VENV_PYTHON.is_file():
        results.append(
            CheckResult(
                "uv virtualenv",
                "FAIL",
                f"{VENV_PYTHON} does not exist",
                hint="Run: uv sync --frozen",
            )
        )
        return results, False

    version_proc = _run(
        [str(VENV_PYTHON), "-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}')"],
        cwd=BPSS_DIR,
        timeout=10,
    )
    if not version_proc or version_proc.returncode != 0:
        results.append(
            CheckResult(
                "uv virtualenv",
                "FAIL",
                f"could not run {VENV_PYTHON}: {_tail((version_proc.stderr if version_proc else 'failed'))}",
                hint="Run: rm -rf .venv && uv sync --frozen",
            )
        )
        return results, False
    version = version_proc.stdout.strip()
    if not version.startswith("3.12."):
        results.append(
            CheckResult(
                "uv virtualenv",
                "FAIL",
                f"virtualenv uses Python {version}, expected 3.12.x",
                hint="Run: rm -rf .venv && uv sync --frozen",
            )
        )
        return results, False
    results.append(CheckResult("uv virtualenv", "PASS", f"Python {version} at {VENV_PYTHON}"))

    probe = (
        "import importlib.util, sys; "
        "missing=[n for n in sys.argv[1:] if importlib.util.find_spec(n) is None]; "
        "print('missing=' + ','.join(missing) if missing else 'ok'); "
        "sys.exit(1 if missing else 0)"
    )
    proc = _run([str(VENV_PYTHON), "-c", probe, "PyQt5", "mutagen"], cwd=BPSS_DIR, timeout=15)
    if proc and proc.returncode == 0:
        results.append(CheckResult("Python runtime packages", "PASS", "PyQt5, mutagen importable"))
    else:
        results.append(
            CheckResult(
                "Python runtime packages",
                "FAIL",
                f"missing or broken packages: {_tail((proc.stdout or proc.stderr) if proc else 'probe failed')}",
                hint="Run: uv sync --frozen",
            )
        )

    if uv_path:
        pip_check = _run(
            [uv_path, "pip", "check", "--python", str(VENV_PYTHON)],
            cwd=BPSS_DIR,
            timeout=30,
        )
        if pip_check and pip_check.returncode == 0:
            results.append(CheckResult("Python environment consistency", "PASS", "uv pip check passed"))
        else:
            results.append(
                CheckResult(
                    "Python environment consistency",
                    "FAIL",
                    f"uv pip check reported problems: {_tail((pip_check.stderr or pip_check.stdout) if pip_check else '')}",
                    hint="Run: uv sync --frozen",
                )
            )
    return results, True


def check_qt_smoke() -> CheckResult:
    if not VENV_PYTHON.is_file():
        return CheckResult("Qt startup smoke test", "SKIP", "virtualenv is unavailable")
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    code = "from PyQt5.QtWidgets import QApplication; app = QApplication([]); print('qt ok')"
    proc = _run([str(VENV_PYTHON), "-c", code], cwd=BPSS_DIR, env=env, timeout=25)
    if proc and proc.returncode == 0:
        return CheckResult("Qt startup smoke test", "PASS", "QApplication started with offscreen platform")
    detail = _tail((proc.stderr or proc.stdout) if proc else "Qt probe failed")
    return CheckResult(
        "Qt startup smoke test",
        "FAIL",
        f"Qt could not start offline: {detail}",
        hint=_runtime_qt_hint(),
    )


def parse_filter_names(output: str) -> set[str]:
    names: set[str] = set()
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 2 and re.fullmatch(r"[TSC.]{2}", parts[0]):
            names.add(parts[1])
    return names


def check_ffmpeg() -> CheckResult:
    override = os.environ.get("BPSS_FFMPEG_PATH", "")
    ffmpeg = override if override and Path(override).is_file() else shutil.which("ffmpeg")
    if not ffmpeg:
        return CheckResult(
            "ffmpeg",
            "FAIL",
            "ffmpeg executable not found",
            hint=_package_hint("ffmpeg", "ffmpeg"),
        )
    version_proc = _run([ffmpeg, "-version"], timeout=10)
    if not version_proc or version_proc.returncode != 0:
        return CheckResult("ffmpeg", "FAIL", f"could not run {ffmpeg} -version")
    version_line = (version_proc.stdout or "").splitlines()[0] if version_proc.stdout else "ffmpeg"
    filters_proc = _run([ffmpeg, "-hide_banner", "-filters"], timeout=15)
    if not filters_proc or filters_proc.returncode != 0:
        return CheckResult("ffmpeg", "FAIL", f"could not list ffmpeg filters: {_tail((filters_proc.stderr if filters_proc else '') or '')}")
    names = parse_filter_names(filters_proc.stdout or "")
    required = ("loudnorm", "alimiter", "asoftclip")
    missing = [name for name in required if name not in names]
    if missing:
        return CheckResult(
            "ffmpeg",
            "FAIL",
            f"{version_line}; missing filters: {', '.join(missing)}",
            hint="Install a newer ffmpeg build that includes loudnorm, alimiter, and asoftclip.",
        )
    return CheckResult("ffmpeg", "PASS", f"{version_line}; required filters present")


def check_wine() -> tuple[list[CheckResult], str | None]:
    results: list[CheckResult] = []
    wine = shutil.which("wine") or shutil.which("wine64")
    if not wine:
        results.append(
            CheckResult(
                "Wine",
                "FAIL",
                "wine/wine64 executable not found",
                hint=_package_hint("wine wine64", "wine"),
            )
        )
        return results, None
    proc = _run([wine, "--version"], timeout=15)
    if not proc or proc.returncode != 0:
        results.append(CheckResult("Wine", "FAIL", f"could not run {wine} --version"))
        return results, wine
    results.append(CheckResult("Wine", "PASS", f"{_tail(proc.stdout or proc.stderr)} ({wine})"))

    missing_tools = [tool for tool in ("wineboot", "winepath", "wineserver") if not shutil.which(tool)]
    if missing_tools:
        results.append(
            CheckResult(
                "Wine support tools",
                "FAIL",
                f"missing: {', '.join(missing_tools)}",
                hint=_package_hint("wine wine64", "wine"),
            )
        )
    else:
        results.append(CheckResult("Wine support tools", "PASS", "wineboot, winepath, wineserver found"))
    return results, wine


def locate_sx_exe() -> Path | None:
    override = os.environ.get("BPSS_SX_PATH", "")
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override).expanduser())
    candidates.extend(
        [
            BPSS_DIR / "sx.exe",
            BPSS_DIR / "bin" / "sx.exe",
            WORKSPACE_DIR / "sx.exe",
        ]
    )
    return find_first_existing(candidates)


_32BIT_WINE_DIRS = (
    "/usr/lib/i386-linux-gnu/wine/i386-unix",
    "/usr/lib/i386-linux-gnu/wine/i386-windows",
    "/usr/lib32/wine/i386-unix",
    "/usr/lib32/wine/i386-windows",
    "/usr/lib/wine/i386-unix",
)


def detect_wine32_support() -> tuple[bool, str]:
    dpkg = shutil.which("dpkg-query") or shutil.which("dpkg")
    if dpkg:
        command = [dpkg, "-W", "-f=${Status}", "wine32:i386"]
        if dpkg.endswith("dpkg"):
            command = [dpkg, "-s", "wine32:i386"]
        proc = _run(command, timeout=10)
        text = ((proc.stdout if proc else "") or "").lower()
        if proc and proc.returncode == 0 and "install ok installed" in text:
            return True, "wine32:i386 is installed"
    pacman = shutil.which("pacman")
    if pacman:
        for package in ("lib32-wine", "wine32"):
            proc = _run([pacman, "-Q", package], timeout=10)
            if proc and proc.returncode == 0:
                return True, f"{package} is installed"
    for directory in _32BIT_WINE_DIRS:
        if Path(directory).is_dir():
            return True, f"32-bit Wine libraries found at {directory}"
    return False, "32-bit Wine support was not detected"


def check_sx_exe() -> tuple[CheckResult, Path | None, str | None]:
    sx_path = locate_sx_exe()
    if not sx_path:
        return (
            CheckResult(
                "sx.exe",
                "FAIL",
                "sx.exe not found (checked BPSS_SX_PATH, bpss/sx.exe, and workspace sx.exe)",
                hint="Place sx.exe next to BPSS.py or set BPSS_SX_PATH.",
            ),
            None,
            None,
        )
    try:
        header = sx_path.read_bytes()[:4096]
    except OSError as exc:
        return CheckResult("sx.exe", "FAIL", f"could not read {sx_path}: {exc}"), sx_path, None
    arch = parse_pe_arch(header)
    if arch is None:
        return (
            CheckResult("sx.exe", "FAIL", f"{sx_path} is not a recognized PE executable"),
            sx_path,
            None,
        )
    if arch == "x86":
        wine32_ok, wine32_detail = detect_wine32_support()
        if wine32_ok:
            return (
                CheckResult(
                    "sx.exe",
                    "PASS",
                    f"{sx_path} is 32-bit (PE i386); {wine32_detail}",
                ),
                sx_path,
                arch,
            )
        detail = f"{sx_path} is 32-bit (PE i386); {wine32_detail}"
        hint = _package_hint(
            "wine32:i386 (after: sudo dpkg --add-architecture i386 && sudo apt update)",
            "the 32-bit Wine package (enable the multilib repository if needed)",
        )
        return CheckResult("sx.exe", "WARN", detail, required=True, hint=hint), sx_path, arch
    return CheckResult("sx.exe", "PASS", f"{sx_path} is {arch} PE executable"), sx_path, arch


def locate_yap() -> Path | None:
    override = os.environ.get("BPSS_YAP_PATH", "")
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override).expanduser())
    candidates.extend(
        [
            BPSS_DIR / "bin" / "YAP",
            BPSS_DIR / "YAP",
            WORKSPACE_DIR / "YAP" / "build" / "YAP",
            WORKSPACE_DIR / "YAP" / "build" / "Release" / "YAP",
        ]
    )
    return find_first_existing(candidates)


def check_yap() -> CheckResult:
    yap = locate_yap()
    if not yap:
        return CheckResult(
            "YAP",
            "FAIL",
            "native YAP binary not found (checked BPSS_YAP_PATH, bpss/bin/YAP, bpss/YAP, YAP/build/YAP)",
            hint="Build YAP natively (build instructions are in YAP/README.md) or set BPSS_YAP_PATH.",
        )
    if not os.access(yap, os.X_OK):
        return CheckResult("YAP", "FAIL", f"{yap} is not executable", hint="Run: chmod +x YAP/build/YAP")
    proc = _run([str(yap), "--help"], cwd=WORKSPACE_DIR, timeout=15)
    if proc and proc.returncode == 0:
        return CheckResult("YAP", "PASS", f"{yap} responded to --help")
    return CheckResult(
        "YAP",
        "FAIL",
        f"{yap} failed --help: {_tail((proc.stderr or proc.stdout) if proc else 'process failed')}",
        hint="Rebuild YAP for this Linux system and ensure Qt6 runtime libraries are installed.",
    )


def check_winetricks() -> CheckResult:
    winetricks = shutil.which("winetricks")
    if winetricks:
        return CheckResult("winetricks", "PASS", winetricks, required=False)
    return CheckResult(
        "winetricks",
        "SKIP",
        "not installed; only needed if sx.exe reports missing MSVC runtime DLLs",
        required=False,
    )


def check_xdg_and_prefix() -> list[CheckResult]:
    results: list[CheckResult] = []
    config_dir = xdg_base("XDG_CONFIG_HOME", ".config") / "bpss"
    data_dir = xdg_base("XDG_DATA_HOME", ".local/share") / "bpss"
    cache_dir = xdg_base("XDG_CACHE_HOME", ".cache") / "bpss"
    prefix = default_wineprefix()

    for label, path in (
        ("XDG config directory", config_dir),
        ("XDG cache directory", cache_dir),
        ("Wine prefix location", prefix),
    ):
        ok, detail = _writable_location(path)
        results.append(CheckResult(label, "PASS" if ok else "FAIL", detail))
    return results


def run_checks() -> list[CheckResult]:
    results: list[CheckResult] = []
    uv_result, uv_path = check_uv()
    results.append(uv_result)
    results.append(check_python_312(uv_path))
    results.append(check_lock(uv_path))
    venv_results, venv_ok = check_venv(uv_path)
    results.extend(venv_results)
    results.append(check_qt_smoke() if venv_ok else CheckResult("Qt startup smoke test", "SKIP", "virtualenv is unavailable"))
    results.append(check_ffmpeg())
    wine_results, _wine = check_wine()
    results.extend(wine_results)
    sx_result, _sx_path, _arch = check_sx_exe()
    results.append(sx_result)
    results.append(check_yap())
    results.append(check_winetricks())
    results.extend(check_xdg_and_prefix())
    return results


def render_text(results: Sequence[CheckResult]) -> str:
    lines = ["BPSS Linux dependency check", "============================"]
    for result in results:
        marker = "optional" if not result.required else "required"
        lines.append(f"[{result.status}] {result.name} ({marker}): {result.detail}")
        if result.hint and result.status in {"FAIL", "WARN"}:
            lines.append(f"       fix: {result.hint}")
    failed = [r for r in results if r.required and r.status == "FAIL"]
    skipped = [r for r in results if r.status == "SKIP"]
    warnings = [r for r in results if r.status == "WARN"]
    lines.append("")
    if failed:
        lines.append("Summary: FAIL - {} required check(s) failed, {} warning(s), {} skipped.".format(len(failed), len(warnings), len(skipped)))
    else:
        lines.append("Summary: PASS - all required dependencies are available ({} warning(s), {} skipped).".format(len(warnings), len(skipped)))
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only BPSS Linux dependency checker")
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON results")
    args = parser.parse_args(argv)

    results = run_checks()
    ok = overall_ok(results)
    if args.json:
        print(
            json.dumps(
                {
                    "ok": ok,
                    "results": [asdict(result) for result in results],
                },
                indent=2,
            )
        )
    else:
        print(render_text(results))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
