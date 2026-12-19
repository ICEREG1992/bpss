"""Detection helpers for using the Windows sx.exe under Wine on Linux."""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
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

