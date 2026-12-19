"""Detection helpers for using the Windows sx.exe under Wine on Linux."""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
from pathlib import Path

import Platform


WINE_CANDIDATES = ("wine", "wine64")
WINE_TOOLS = ("wineboot", "winepath", "wineserver")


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
