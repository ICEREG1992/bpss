"""Locate Burnout Paradise installations inside regular and Flatpak Steam libraries."""

from __future__ import annotations

import os
import re
from pathlib import Path


KNOWN_APP_IDS = {"1238080", "24740"}


def _unescape_vdf(value: str) -> str:
    return re.sub(r"\\(.)", lambda match: {"n": "\n", "t": "\t"}.get(match.group(1), match.group(1)), value)


def default_steam_roots() -> list[Path]:
    home = Path.home()
    roots: list[Path] = []
    for env_name in ("STEAM_DIR", "STEAM_ROOT"):
        value = os.environ.get(env_name)
        if value:
            roots.append(Path(value).expanduser())
    if os.name == "nt":
        for env_name in ("ProgramFiles(x86)", "ProgramFiles"):
            value = os.environ.get(env_name)
            if value:
                roots.append(Path(value) / "Steam")
    else:
        roots.extend(
            [
                home / ".steam" / "steam",
                home / ".steam" / "root",
                home / ".local" / "share" / "Steam",
                home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
                home / ".var" / "app" / "com.valvesoftware.Steam" / ".steam" / "steam",
                home / ".snap" / "steam" / "common" / ".local" / "share" / "Steam",
            ]
        )
    unique: list[Path] = []
    seen = set()
    for root in roots:
        key = os.path.normpath(str(root))
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return unique


def parse_library_folder_paths(vdf_path) -> list[Path]:
    path = Path(vdf_path)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    raw_paths = []
    for match in re.finditer(r'"path"\s+"((?:[^"\\]|\\.)*)"', text):
        raw_paths.append(_unescape_vdf(match.group(1)))
    for match in re.finditer(r'^\s*"\d+"\s+"((?:[^"\\]|\\.)*)"', text, re.MULTILINE):
        raw_paths.append(_unescape_vdf(match.group(1)))
    paths = []
    seen = set()
    for raw in raw_paths:
        candidate = Path(raw)
        if not candidate.is_absolute():
            continue
        key = os.path.normpath(str(candidate))
        if key not in seen:
            seen.add(key)
            paths.append(candidate)
    return paths


def steam_libraries(steam_root) -> list[Path]:
    root = Path(steam_root).expanduser()
    candidates = [root]
    candidates.extend(parse_library_folder_paths(root / "steamapps" / "libraryfolders.vdf"))
    libraries = []
    seen = set()
    for candidate in candidates:
        try:
            key = os.path.realpath(str(candidate)) if candidate.exists() else os.path.normpath(str(candidate))
        except OSError:
            key = os.path.normpath(str(candidate))
        if key not in seen:
            seen.add(key)
            libraries.append(candidate)
    return libraries


def _extract_acf_field(text: str, field: str):
    match = re.search(r'"' + re.escape(field) + r'"\s+"((?:[^"\\]|\\.)*)"', text)
    if not match:
        return None
    return _unescape_vdf(match.group(1))


def _manifest_game_info(manifest: Path):
    match = re.match(r"appmanifest_(\d+)\.acf$", manifest.name, re.IGNORECASE)
    app_id = match.group(1) if match else ""
    try:
        text = manifest.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    name = _extract_acf_field(text, "name") or ""
    install_dir = _extract_acf_field(text, "installdir")
    return app_id, name, install_dir


def _looks_like_burnout(path: Path) -> bool:
    if not path.is_dir():
        return False
    try:
        return any(child.is_dir() and child.name.casefold() == "sound" for child in path.iterdir())
    except OSError:
        return False


def _library_activity(library: Path) -> float:
    newest = 0.0
    candidates = [
        library / "config" / "config.vdf",
        library / "steamapps" / "libraryfolders.vdf",
        library / "steamapps" / "appmanifest_1238080.acf",
        library / "steam.pid",
        library.parent / "steam.pid",
    ]
    userdata = library / "userdata"
    if userdata.is_dir():
        try:
            candidates.extend(userdata.glob("*/config/localconfig.vdf"))
        except OSError:
            pass
    for candidate in candidates:
        try:
            mtime = candidate.stat().st_mtime
        except OSError:
            continue
        if mtime > newest:
            newest = mtime
    return newest


def find_burnout_installations(steam_roots=None) -> list[Path]:
    roots = default_steam_roots() if steam_roots is None else [Path(r).expanduser() for r in steam_roots]
    libraries = []
    seen_libraries = set()
    for root in roots:
        for library in steam_libraries(root):
            try:
                key = os.path.realpath(str(library)) if library.exists() else os.path.normpath(str(library))
            except OSError:
                key = os.path.normpath(str(library))
            if key not in seen_libraries:
                seen_libraries.add(key)
                libraries.append(library)

    found = {}
    for library in libraries:
        score = _library_activity(library)

        def add_candidate(candidate: Path):
            if not _looks_like_burnout(candidate):
                return
            try:
                key = os.path.realpath(str(candidate))
            except OSError:
                key = os.path.normpath(str(candidate))
            resolved = candidate.resolve() if candidate.exists() else candidate
            existing = found.get(key)
            if existing is None or score > existing[1]:
                found[key] = (resolved, score)

        steamapps = library / "steamapps"
        if not steamapps.is_dir():
            continue
        try:
            manifests = list(steamapps.glob("appmanifest_*.acf"))
        except OSError:
            manifests = []
        for manifest in manifests:
            info = _manifest_game_info(manifest)
            if not info:
                continue
            app_id, name, install_dir = info
            name_lower = name.casefold()
            if app_id in KNOWN_APP_IDS or ("burnout" in name_lower and "paradise" in name_lower):
                if install_dir:
                    add_candidate(steamapps / "common" / install_dir)
        common = steamapps / "common"
        if common.is_dir():
            try:
                entries = list(common.iterdir())
            except OSError:
                entries = []
            for entry in entries:
                name_lower = entry.name.casefold()
                if "burnout" in name_lower and "paradise" in name_lower:
                    add_candidate(entry)
    ordered = sorted(found.values(), key=lambda item: item[1], reverse=True)
    return [path for path, _score in ordered]


def find_burnout_installation(steam_roots=None) -> Path | None:
    installations = find_burnout_installations(steam_roots)
    return installations[0] if installations else None
