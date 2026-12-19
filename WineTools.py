"""Detection helpers for using the Windows sx.exe under Wine on Linux."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import Platform


WINE_CANDIDATES = ("wine", "wine64")
WINE_TOOLS = ("wineboot", "winepath", "wineserver")
_PREFIX_LOCK = threading.Lock()


def parse_pe_arch_bytes(data: bytes) -> str | None:
    if len(data) < 0x40 or data[:2] != b"MZ":
        return None
    (e_lfanew,) = struct.unpack_from("<I", data, 0x3C)
    if e_lfanew + 6 > len(data) or data[e_lfanew : e_lfanew + 4] != b"PE\x00\x00":
        return None
    (machine,) = struct.unpack_from("<H", data, e_lfanew + 4)
    if machine == 0x8664:
        return "x64"
    if machine == 0x014C:
        return "x86"
    return None


def inspect_sx_architecture(sx_path) -> dict:
    path = Path(sx_path)
    if not path.is_file():
        return {"path": str(path), "exists": False, "arch": None, "is_32bit": False}
    try:
        header = path.read_bytes()[:4096]
    except OSError as exc:
        return {"path": str(path), "exists": True, "arch": None, "is_32bit": False, "error": str(exc)}
    arch = parse_pe_arch_bytes(header)
    return {
        "path": str(path),
        "exists": True,
        "arch": arch,
        "is_32bit": arch == "x86",
        "is_64bit": arch == "x64",
    }


def looks_like_pe(path) -> bool:
    try:
        data = Path(path).read_bytes()[:4096]
    except OSError:
        return False
    return parse_pe_arch_bytes(data) is not None


def find_wine() -> dict:
    command = None
    for candidate in WINE_CANDIDATES:
        found = shutil.which(candidate)
        if found:
            command = found
            break
    if not command:
        return {"path": None, "version": None, "ok": False, "error": "wine/wine64 not found on PATH"}
    try:
        proc = subprocess.run(
            [command, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            **Platform.hidden_process_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"path": command, "version": None, "ok": False, "error": str(exc)}
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        return {
            "path": command,
            "version": None,
            "ok": False,
            "error": detail[-1] if detail else f"wine --version exited with {proc.returncode}",
        }
    version = (proc.stdout or proc.stderr or "").strip().splitlines()[0]
    return {"path": command, "version": version, "ok": True, "error": None}


def find_wine_tools() -> dict:
    tools = {}
    missing = []
    for tool in WINE_TOOLS:
        path = shutil.which(tool)
        tools[tool] = path
        if not path:
            missing.append(tool)
    return {"tools": tools, "missing": missing, "ok": not missing}


def inspect_wine_environment(sx_path=None) -> dict:
    wine = find_wine()
    tools = find_wine_tools()
    result = {
        "wine": wine,
        "tools": tools,
        "ok": bool(wine.get("ok") and tools.get("ok")),
        "missing": list(tools.get("missing", [])),
        "sx": None,
    }
    if not wine.get("ok"):
        result["missing"].insert(0, "wine")
    if sx_path:
        result["sx"] = inspect_sx_architecture(sx_path)
    return result


def prefix_initialized(prefix) -> bool:
    prefix = Path(prefix)
    return (prefix / "system.reg").is_file() and (prefix / "drive_c").is_dir()


def build_wine_env(prefix, *, create: bool = False) -> dict:
    env = os.environ.copy()
    env["WINEPREFIX"] = str(prefix)
    env["WINEDEBUG"] = "-all"
    env["WINEDLLOVERRIDES"] = "mscoree,mshtml="
    if create:
        env["WINEARCH"] = "win64"
    else:
        env.pop("WINEARCH", None)
    return env


def _tail(text: str, limit: int = 1200) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return "..." + text[-limit:]


def _kill_process_group(proc):
    if proc.poll() is not None:
        return
    try:
        if os.name == "posix":
            import signal

            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            try:
                proc.wait(timeout=2)
                return
            except subprocess.TimeoutExpired:
                pass
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
    except OSError:
        pass


def _run_wineboot_command(wineboot, env, timeout=120):
    kwargs = dict(
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    if os.name == "posix":
        kwargs["start_new_session"] = True
    proc = subprocess.Popen([wineboot, "-u"], **kwargs)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_process_group(proc)
        try:
            proc.communicate(timeout=1)
        except Exception:
            pass
        raise RuntimeError(f"Wine prefix initialization timed out after {timeout} seconds.")
    except Exception:
        _kill_process_group(proc)
        raise
    if proc.returncode != 0:
        raise RuntimeError(
            f"wineboot failed with exit code {proc.returncode}: {_tail(stderr or stdout)}"
        )
    return stdout or "", stderr or ""


def _find_wineboot() -> str | None:
    return shutil.which("wineboot")


def ensure_wine_prefix(prefix=None, *, wineboot=None, timeout=120) -> Path:
    """Create and initialize a managed Wine prefix if needed.

    Existing initialized prefixes are reused without setting WINEARCH.  A
    non-empty uninitialized prefix is never deleted; an error asks the user to
    move it aside for diagnosis instead.
    """
    prefix = Path(prefix) if prefix is not None else Platform.wine_prefix_dir()
    if prefix_initialized(prefix):
        return prefix

    with _PREFIX_LOCK:
        if prefix_initialized(prefix):
            return prefix
        if prefix.exists():
            if not prefix.is_dir() or any(prefix.iterdir()):
                raise RuntimeError(
                    f"Wine prefix at {prefix} exists but is not initialized "
                    "(missing system.reg/drive_c). Move or remove that directory and retry."
                )
        wineboot_cmd = wineboot or _find_wineboot()
        if not wineboot_cmd:
            raise RuntimeError(
                "wineboot was not found. Install Wine (Debian/Ubuntu: sudo apt install wine wine64; "
                "Arch: sudo pacman -S wine)."
            )
        prefix.parent.mkdir(parents=True, exist_ok=True)
        env = build_wine_env(prefix, create=True)
        try:
            _run_wineboot_command(wineboot_cmd, env, timeout=timeout)
        except Exception as exc:
            Platform.append_log(
                "wine_setup.log",
                f"wineboot failed for {prefix} at {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}: {exc}\n",
            )
            raise
        if not prefix_initialized(prefix):
            raise RuntimeError(
                f"wineboot completed but the Wine prefix at {prefix} was not initialized (missing system.reg/drive_c)."
            )
        return prefix


_SAFE_SX_PATH_RE = re.compile(r"^[A-Za-z0-9 _.\-()\\/:]+$")
_MAX_SX_PATH_LENGTH = 240


def translate_path_windows(path, *, env=None, winepath=None) -> str:
    if winepath is None:
        winepath = shutil.which("winepath")
    if not winepath:
        raise RuntimeError(
            "winepath was not found. Install Wine (Debian/Ubuntu: sudo apt install wine wine64; "
            "Arch: sudo pacman -S wine)."
        )
    try:
        proc = subprocess.run(
            [winepath, "-w", str(path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"winepath failed while translating {path}: {exc}") from None
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        detail = _tail((proc.stderr or proc.stdout) if proc else "")
        raise RuntimeError(f"winepath failed for {path} (exit {proc.returncode}): {detail}")
    return proc.stdout.strip().splitlines()[-1].strip()


def _sx_path_is_safe(windows_path: str) -> bool:
    return (
        bool(windows_path)
        and len(windows_path) <= _MAX_SX_PATH_LENGTH
        and bool(_SAFE_SX_PATH_RE.fullmatch(windows_path))
    )


def _staging_root() -> Path:
    candidates = [Platform.work_dir() / "sx_stage", Path(tempfile.gettempdir()) / "bpss-sx-stage"]
    for candidate in candidates:
        text = str(candidate)
        if len(text) <= 120 and re.fullmatch(r"[A-Za-z0-9 _.\-()/]+", text):
            return candidate
    return candidates[-1]


def _stage_input_file(src) -> Path:
    src = Path(src)
    staging = _staging_root()
    staging.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(str(src.resolve()).encode("utf-8")).hexdigest()[:12]
    suffix = src.suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,5}", suffix):
        suffix = ".wav"
    dst = staging / f"in_{digest}{suffix}"
    if dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        try:
            size = src.stat().st_size
            free = shutil.disk_usage(staging).free
        except OSError as exc:
            raise RuntimeError(f"Could not inspect staging space for {src}: {exc}") from None
        if free < size:
            raise RuntimeError(
                f"Not enough free space to stage {src} in {staging}: need {size} bytes, {free} free."
            )
        try:
            shutil.copy2(src, dst)
        except OSError as exc:
            raise RuntimeError(f"Could not stage {src} to {dst}: {exc}") from None
    return dst


def _stage_output_base(canonical: Path) -> Path:
    staging = _staging_root()
    staging.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(str(canonical).encode("utf-8")).hexdigest()[:12]
    return staging / f"out_{digest}"


def prepare_sx_invocation(source_path, output_path, *, prefix=None, timeout=120):
    """Prepare Wine execution details and translate/stage paths for sx."""
    prefix = ensure_wine_prefix(prefix, timeout=timeout)
    wine_info = find_wine()
    if not wine_info.get("ok"):
        raise RuntimeError(f"Wine is not available: {wine_info.get('error') or 'wine/wine64 not found'}")
    wine = wine_info["path"]
    winepath = shutil.which("winepath")
    if not winepath:
        raise RuntimeError(
            "winepath was not found. Install Wine (Debian/Ubuntu: sudo apt install wine wine64; "
            "Arch: sudo pacman -S wine)."
        )
    env = build_wine_env(prefix, create=False)
    cleanup = []

    try:
        input_windows = translate_path_windows(source_path, env=env, winepath=winepath)
        actual_input = Path(source_path)
        staged_input = False
        if not _sx_path_is_safe(input_windows):
            actual_input = _stage_input_file(source_path)
            cleanup.append(actual_input)
            staged_input = True
            input_windows = translate_path_windows(actual_input, env=env, winepath=winepath)
            if not _sx_path_is_safe(input_windows):
                raise RuntimeError(f"Could not create a short ASCII-safe sx input path: {input_windows}")

        canonical_output = Path(output_path)
        output_windows = translate_path_windows(canonical_output, env=env, winepath=winepath)
        actual_output = canonical_output
        staged_output = False
        if not _sx_path_is_safe(output_windows):
            actual_output = _stage_output_base(canonical_output)
            staged_output = True
            output_windows = translate_path_windows(actual_output, env=env, winepath=winepath)
            if not _sx_path_is_safe(output_windows):
                raise RuntimeError(f"Could not create a short ASCII-safe sx output path: {output_windows}")
    except Exception:
        for path in cleanup:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise

    return {
        "prefix": str(prefix),
        "wine": wine,
        "env": env,
        "input_path": str(actual_input),
        "input_windows": input_windows,
        "staged_input": staged_input,
        "output_base": str(actual_output),
        "output_canonical": str(canonical_output),
        "output_windows": output_windows,
        "staged_output": staged_output,
        "cleanup": cleanup,
    }

