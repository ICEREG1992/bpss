"""Platform and XDG path helpers for BPSS.

On Linux, writable state lives under the XDG base directories.  On Windows,
the original working-directory-relative layout is preserved.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


def is_windows() -> bool:
    return sys.platform.startswith("win")


def is_linux() -> bool:
    return sys.platform.startswith("linux")


def _xdg_base(override_env: str, xdg_env: str, fallback_relative: str) -> Path:
    override = os.environ.get(override_env, "")
    if override and os.path.isabs(override):
        return Path(override)
    value = os.environ.get(xdg_env, "")
    if value and os.path.isabs(value):
        base = Path(value)
    else:
        base = Path.home() / fallback_relative
    return base / "bpss"


def config_dir() -> Path:
    if is_windows():
        return Path(".")
    return _xdg_base("BPSS_CONFIG_DIR", "XDG_CONFIG_HOME", ".config")


def data_dir() -> Path:
    if is_windows():
        return Path(".")
    return _xdg_base("BPSS_DATA_DIR", "XDG_DATA_HOME", ".local/share")


def cache_dir() -> Path:
    if is_windows():
        return Path("temp")
    return _xdg_base("BPSS_CACHE_DIR", "XDG_CACHE_HOME", ".cache")


def work_dir() -> Path:
    if is_windows():
        return Path("temp")
    return cache_dir() / "work"


def sx_cache_dir() -> Path:
    return cache_dir() / "sx_cache"


def soundtracks_dir() -> Path:
    return data_dir() / "soundtracks"


def settings_path() -> Path:
    return config_dir() / "settings.json"


def pointer_cache_path(key: str) -> Path:
    return data_dir() / f"{key}.json"


def wine_prefix_dir() -> Path:
    override = os.environ.get("BPSS_WINEPREFIX", "")
    if override:
        path = Path(override).expanduser()
        if path.is_absolute():
            return path
    return data_dir() / "wineprefix"


def ensure_dir(path: Path) -> Path:
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def atomic_write_json(path: Path, data: Any, *, indent: int = 4, ensure_ascii: bool = False) -> None:
    path = Path(path)
    ensure_dir(path.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=indent, ensure_ascii=ensure_ascii)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def hidden_process_kwargs() -> dict[str, Any]:
    if not is_windows():
        return {}
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
