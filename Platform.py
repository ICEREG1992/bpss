"""Platform and XDG path helpers for BPSS.

On Linux, writable state lives under the XDG base directories.  On Windows,
the original working-directory-relative layout is preserved.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any


APP_DIR = Path(__file__).resolve().parent
_LOG_LOCK = threading.Lock()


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


def log_dir() -> Path:
    return cache_dir() / "logs"


def append_log(name: str, text: str) -> Path | None:
    try:
        target = ensure_dir(log_dir()) / name
        with _LOG_LOCK:
            with open(target, "a", encoding="utf-8") as handle:
                handle.write(text)
        return target
    except OSError:
        return None


POSIX_ERROR_HINTS = {
    errno.EACCES: (
        "Permission denied. Check that your user owns the game directory and its files, "
        "close Burnout Paradise, and ensure the files are not read-only."
    ),
    errno.EPERM: "Operation not permitted. Check file ownership and permissions.",
    errno.EROFS: "The target filesystem is read-only. Move the game or choose a writable location.",
    errno.ENOSPC: "No space left on device. Free some disk space and try again.",
    errno.EBUSY: "A file is busy. Close Burnout Paradise (and any tools using the game files) and retry.",
    errno.ENOENT: "A required file or directory was not found. Check the configured game directory.",
    errno.ENAMETOOLONG: "The path is too long. Move the file to a shorter path.",
}


def describe_os_error(error: OSError, action: str, *, windows: bool | None = None) -> tuple[str, bool]:
    """Return an actionable error message and whether to show the filename tip."""
    err_no = getattr(error, "errno", None)
    detail = error.strerror or str(error) or "Unknown error"
    filename = getattr(error, "filename", None)
    path_hint = f"\nPath: {filename}" if filename else ""
    msg = f"{action} Error: {detail}{path_hint}"
    show_path_tip = True
    use_windows = is_windows() if windows is None else windows
    if use_windows:
        winerror = getattr(error, "winerror", None)
        if winerror in (32, 33) or "being used by another process" in detail.lower():
            show_path_tip = False
    else:
        hint = POSIX_ERROR_HINTS.get(err_no)
        if hint:
            msg += f"\n\n{hint}"
        if err_no in {errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOSPC, errno.EBUSY}:
            show_path_tip = False
    return msg, show_path_tip


def _legacy_candidates(name: str) -> list[Path]:
    candidates: list[Path] = []
    for base in (Path.cwd(), APP_DIR):
        candidate = base / name
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = candidate
        if all(resolved != existing for existing in candidates):
            candidates.append(resolved)
    return candidates


def _copy_missing_file(src: Path, dst: Path) -> bool:
    if not src.is_file() or dst.exists():
        return False
    ensure_dir(dst.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=str(dst.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copy2(src, tmp_path)
        os.replace(tmp_path, dst)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return True


def migrate_legacy_settings() -> bool:
    if is_windows():
        return False
    target = settings_path()
    if target.exists():
        return False
    for source in _legacy_candidates("settings.json"):
        if source == target:
            continue
        if _copy_missing_file(source, target):
            return True
    return False


def migrate_legacy_pointer(key: str) -> bool:
    if is_windows():
        return False
    target = pointer_cache_path(key)
    if target.exists():
        return False
    name = f"{key}.json"
    for source in _legacy_candidates(name):
        if source == target:
            continue
        if _copy_missing_file(source, target):
            return True
    return False


def migrate_legacy_soundtracks() -> int:
    if is_windows():
        return 0
    target = soundtracks_dir()
    copied = 0
    for source_root in _legacy_candidates("soundtracks"):
        if not source_root.is_dir():
            continue
        try:
            if source_root.resolve() == target.resolve():
                continue
        except OSError:
            pass
        for dirpath, _dirnames, filenames in os.walk(source_root):
            dir_path = Path(dirpath)
            rel_dir = dir_path.relative_to(source_root)
            for filename in filenames:
                src = dir_path / filename
                dst = target / rel_dir / filename
                if _copy_missing_file(src, dst):
                    copied += 1
    return copied


def migrate_legacy_state() -> tuple[bool, int]:
    return migrate_legacy_settings(), migrate_legacy_soundtracks()
