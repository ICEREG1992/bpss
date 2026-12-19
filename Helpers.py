import os
import sys
import re
import errno
import hashlib
from pathlib import Path

import Platform

MAX_PATH_LENGTH = 240
MAX_FILENAME_LENGTH = 120
EXTENDED_PATH_PREFIX = "\\\\?\\"
SAFE_PATH_RE = re.compile(r"^[A-Za-z0-9 _.\-()\\/:]+$")
SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9 _.\-()]+$")

def resource_path(path):
    base_path = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base_path, path)


class AmbiguousPathError(RuntimeError):
    pass


_WINDOWS_ABSOLUTE_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")


def resolve_soundtrack_source(raw):
    """Resolve a soundtrack source path for the current platform.

    Backslashes from Windows-created soundtrack files are normalized.  Relative
    paths (such as zip source paths like ``soundtracks/<name>/<file>``) are
    resolved against the BPSS data directory instead of the process cwd.
    Windows absolute paths are rejected on non-Windows systems.
    """
    raw = (raw or "").strip()
    if not raw:
        return Path("")
    if not Platform.is_windows() and _WINDOWS_ABSOLUTE_RE.match(raw):
        raise ValueError(
            f"Source path \"{raw}\" uses Windows absolute-path syntax and cannot be opened on this system. "
            "Update the row's source file to a local audio file."
        )
    normalized = raw.replace("\\", "/")
    path = Path(normalized)
    if path.is_absolute():
        return path
    if re.match(r"^[A-Za-z]:", normalized):
        return path
    return Platform.data_dir() / path


def normalize_zip_member(name):
    """Validate and normalize a zip member name against path traversal."""
    normalized = (name or "").replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if not normalized or normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise ValueError(f"Unsafe zip member path: {name!r}")
    parts = normalized.split("/")
    if any(part == ".." for part in parts):
        raise ValueError(f"Unsafe zip member path (path traversal): {name!r}")
    return normalized


def resolve_case_insensitive(path, *, allow_missing_leaf=False):
    """Resolve an existing path case-insensitively on case-sensitive systems.

    Exact component matches win.  Otherwise a unique casefold match is used;
    multiple matches raise AmbiguousPathError.  With allow_missing_leaf=True,
    a missing final component is returned under its resolved existing parent.
    """
    path = Path(os.path.normpath(os.fspath(path)))
    if Platform.is_windows():
        return path
    if path.exists():
        return path
    if not path.parts:
        return path

    if path.is_absolute():
        current = Path(path.anchor)
        parts = path.parts[1:]
    else:
        current = Path(".")
        parts = path.parts

    for index, part in enumerate(parts):
        is_last = index == len(parts) - 1
        candidate = current / part
        if candidate.exists() or candidate.is_symlink():
            current = candidate
            continue
        parent = current if str(current) else Path(".")
        try:
            entries = list(parent.iterdir())
        except FileNotFoundError:
            if allow_missing_leaf and is_last:
                return candidate
            raise FileNotFoundError(errno.ENOENT, f"Path not found: {candidate}", str(candidate)) from None
        matches = [entry for entry in entries if entry.name.casefold() == part.casefold()]
        if len(matches) == 1:
            current = matches[0]
            continue
        if len(matches) > 1:
            names = ", ".join(str(m) for m in matches)
            raise AmbiguousPathError(f"Ambiguous case-insensitive path {candidate}: matches {names}")
        if allow_missing_leaf and is_last:
            return candidate
        raise FileNotFoundError(errno.ENOENT, f"Path not found: {candidate}", str(candidate))
    return current

def validate_path_rules(path, label, extensions=None, enforce_filename_rules=False):
    cleaned = (path or "").strip()
    if not cleaned:
        return None, "Invalid Path", f"{label} path is empty."

    normalized = os.path.normpath(cleaned)
    filename = os.path.basename(normalized)

    if normalized.startswith(EXTENDED_PATH_PREFIX):
        return None, "Unsupported Path Syntax", (
            f"{label} uses extended Windows path syntax (\\\\?\\), which is not supported by sx.\n\n"
            f"Path:\n{normalized}"
        )

    if not SAFE_PATH_RE.fullmatch(normalized):
        return None, "Unsupported Characters", (
            f"{label} path contains unsupported characters.\n"
            "Use only letters, numbers, spaces, dashes, underscores, periods, slashes, and parentheses.\n\n"
            f"Path:\n{normalized}"
        )

    if len(normalized) > MAX_PATH_LENGTH:
        return None, "Path Too Long", (
            f"{label} path is too long ({len(normalized)} characters).\n"
            f"Maximum supported length is {MAX_PATH_LENGTH} characters.\n\n"
            f"Path:\n{normalized}"
        )

    if enforce_filename_rules:
        if len(filename) > MAX_FILENAME_LENGTH:
            return None, "File Name Too Long", (
                f"{label} file name is too long ({len(filename)} characters).\n"
                f"Maximum supported length is {MAX_FILENAME_LENGTH} characters.\n\n"
                f"File name:\n{filename}"
            )

        if not SAFE_FILENAME_RE.fullmatch(filename):
            return None, "Unsupported Characters", (
                f"{label} file name contains unsupported characters.\n"
                "Use only letters, numbers, spaces, dashes, underscores, periods, and parentheses.\n\n"
                f"File name:\n{filename}"
            )

    if extensions:
        expected = tuple(ext.lower() for ext in extensions)
        if not normalized.lower().endswith(expected):
            return None, "Incorrect Format", (
                f"{label} must use one of these extensions: {', '.join(extensions)}."
            )

    return normalized, None, None

def require_path_rules(path, label, extensions=None, enforce_filename_rules=False):
    normalized, _, error_message = validate_path_rules(
        path,
        label,
        extensions=extensions,
        enforce_filename_rules=enforce_filename_rules,
    )
    if error_message:
        raise ValueError(error_message)
    return normalized

def hash_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()

def coerce_bool(val, default=False):
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        normalized = val.strip().lower()
        if normalized in ("true", "1", "yes", "on"):
            return True
        if normalized in ("false", "0", "no", "off", ""):
            return False
    if isinstance(val, (int, float)):
        return bool(val)
    return default

def col_to_key(col):
    match col:
        case 0:
            return "index"
        case 1:
            return "title"
        case 2:
            return "album"
        case 3:
            return "artist"
        case 4:
            return "stream"
        case 5:
            return "source"
