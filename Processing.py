import json
import math
import os
import re
import shutil
import struct
import subprocess
import zipfile
import hashlib
import datetime
import errno
import signal
import tempfile
import time
from pathlib import Path
import mutagen
from concurrent.futures import ThreadPoolExecutor, as_completed
from HexNavigator import HexNavigator
from Helpers import resource_path, require_path_rules, hash_file, resolve_case_insensitive, resolve_soundtrack_source
from PyQt5.QtCore import QThread
import Platform
import WineTools

TARGET_LUFS_CLASSICAL = -6
TARGET_LUFS = -4.5
REQUIRED_FFMPEG_FILTERS = ("loudnorm", "alimiter", "asoftclip")
_FFMPEG_VALIDATED: set[str] = set()


class ConversionCancelled(Exception):
    pass


def _terminate_process_tree(proc):
    if proc.poll() is not None:
        return
    try:
        if os.name == "posix":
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
            try:
                proc.terminate()
                proc.wait(timeout=2)
                return
            except subprocess.TimeoutExpired:
                pass
            proc.kill()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
    except OSError:
        pass


def _run_cancellable(command, is_cancelled=None, poll_interval=0.05, env=None, timeout=None):
    kwargs = dict(
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if env is not None:
        kwargs["env"] = env
    kwargs.update(Platform.hidden_process_kwargs())
    if os.name == "posix":
        kwargs["start_new_session"] = True
    else:
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    proc = subprocess.Popen(list(command), **kwargs)
    stdout = ""
    stderr = ""
    start_time = time.monotonic()
    try:
        while True:
            if is_cancelled and is_cancelled():
                _terminate_process_tree(proc)
                raise ConversionCancelled("Conversion canceled")
            if timeout is not None and time.monotonic() - start_time > timeout:
                _terminate_process_tree(proc)
                try:
                    proc.communicate(timeout=1)
                except Exception:
                    pass
                raise subprocess.TimeoutExpired(list(command), timeout)
            try:
                stdout, stderr = proc.communicate(timeout=poll_interval)
                break
            except subprocess.TimeoutExpired:
                continue
    except ConversionCancelled:
        try:
            proc.communicate(timeout=1)
        except Exception:
            pass
        raise
    except Exception:
        if proc.poll() is None:
            _terminate_process_tree(proc)
        raise
    finally:
        if proc.poll() is None:
            _terminate_process_tree(proc)
    return subprocess.CompletedProcess(list(command), proc.returncode, stdout or "", stderr or "")


def _process_tail(result, max_chars=1200):
    text = ((getattr(result, "stderr", "") or "") + "\n" + (getattr(result, "stdout", "") or "")).strip()
    if not text:
        return ""
    if len(text) > max_chars:
        return "..." + text[-max_chars:]
    return text


def _log_failure(label, command, result):
    try:
        timestamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
        text = (
            f"[{timestamp}] {label}\n"
            f"command: {command!r}\n"
            f"exit: {getattr(result, 'returncode', None)}\n"
            f"stdout:\n{getattr(result, 'stdout', '') or ''}\n"
            f"stderr:\n{getattr(result, 'stderr', '') or ''}\n\n"
        )
        Platform.append_log("process.log", text)
    except Exception:
        pass


def resolve_ffmpeg():
    override = os.environ.get("BPSS_FFMPEG_PATH", "")
    if override:
        if os.path.isfile(override) and os.access(override, os.X_OK):
            return override
        raise RuntimeError(f"ffmpeg configured via BPSS_FFMPEG_PATH is not executable: {override}")
    if Platform.is_windows():
        bundled = resource_path("ffmpeg.exe")
        if os.path.isfile(bundled):
            return bundled
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise RuntimeError(
        "ffmpeg executable not found. Install ffmpeg (Debian/Ubuntu: sudo apt install ffmpeg; "
        "Arch: sudo pacman -S ffmpeg) or set BPSS_FFMPEG_PATH."
    )


def _ffmpeg_filter_names(output):
    names = set()
    for line in (output or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and re.fullmatch(r"[TSC.]{2}", parts[0]):
            names.add(parts[1])
    return names


def validate_ffmpeg(ffmpeg_exe=None):
    ffmpeg = ffmpeg_exe or resolve_ffmpeg()
    if ffmpeg in _FFMPEG_VALIDATED:
        return ffmpeg
    version = subprocess.run(
        [ffmpeg, "-version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        **Platform.hidden_process_kwargs(),
    )
    if version.returncode != 0:
        _log_failure("ffmpeg version check", [ffmpeg, "-version"], version)
        raise RuntimeError(f"ffmpeg could not be started ({ffmpeg}):\n{_process_tail(version)}")
    filters = subprocess.run(
        [ffmpeg, "-hide_banner", "-filters"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        **Platform.hidden_process_kwargs(),
    )
    if filters.returncode != 0:
        _log_failure("ffmpeg filter check", [ffmpeg, "-hide_banner", "-filters"], filters)
        raise RuntimeError(f"could not list ffmpeg filters ({ffmpeg}):\n{_process_tail(filters)}")
    available = _ffmpeg_filter_names(filters.stdout)
    missing = [name for name in REQUIRED_FFMPEG_FILTERS if name not in available]
    if missing:
        raise RuntimeError(
            "ffmpeg is missing required filters: " + ", ".join(missing) + ". Install a newer ffmpeg build."
        )
    _FFMPEG_VALIDATED.add(ffmpeg)
    return ffmpeg


def run_external(command, action):
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        **Platform.hidden_process_kwargs(),
    )
    if result.returncode != 0:
        _log_failure(action, command, result)
        tail = _process_tail(result)
        detail = f"\n{tail}" if tail else ""
        raise RuntimeError(f"{action} failed with exit code {result.returncode}.{detail}")
    return result


def run_ffmpeg(args, ffmpeg_exe=None, is_cancelled=None):
    ffmpeg = ffmpeg_exe or resolve_ffmpeg()
    command = [ffmpeg, "-hide_banner", "-nostdin", *args]
    if is_cancelled is not None:
        return _run_cancellable(command, is_cancelled=is_cancelled)
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        **Platform.hidden_process_kwargs(),
    )

def get_samplerate(path):
    try:
        audio = mutagen.File(path)
        rate = getattr(getattr(audio, "info", None), "sample_rate", None)
        return int(rate) if rate else None
    except Exception:
        return None

def measure_loudness(path, is_cancelled=None):
    result = run_ffmpeg([
        "-i", path, "-vn",
        "-af", "loudnorm=I=-14:TP=-1:LRA=11:print_format=json",
        "-f", "null", "-",
    ], is_cancelled=is_cancelled)
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", result.stderr, re.S)
    if not match:
        return None
    try:
        raw = json.loads(match.group(0))
        integrated = float(raw["input_i"])
        if not math.isfinite(integrated):  # silent file -> "-inf"
            return None
        return {
            "integrated": round(integrated, 2),
            "true_peak": round(float(raw["input_tp"]), 2),
            "lra": round(float(raw["input_lra"]), 2),
        }
    except (KeyError, ValueError):
        return None

def mix_audio(src, dst, target_samplerate=None, target_lufs=None, max_gain_db=24.0, is_cancelled=None):
    filters = []
    if target_samplerate:
        filters.append(f"aresample={int(target_samplerate)}")
    if target_lufs is not None:
        loud = measure_loudness(src, is_cancelled=is_cancelled)
        if loud is not None:
            pre_gain = max(-max_gain_db, min(max_gain_db, -12 - loud["integrated"]))
            drive = target_lufs + 12  # 7.5 dB for -4.5, 6 dB for -6
            filters.append(f"volume={pre_gain:.2f}dB")
            filters.append("acompressor=threshold=0.35:ratio=4:attack=5:release=80")
            filters.append(f"volume={drive:.2f}dB")  # maximize after compressing
            filters.append("asoftclip=type=tanh")
            filters.append("alimiter=limit=0.97:attack=1:release=20:level=false")

    args = ["-y", "-i", src, "-vn"]
    if filters:
        args += ["-af", ",".join(filters)]
    if target_samplerate:
        args += ["-ar", str(int(target_samplerate))]
    args += ["-c:a", "pcm_s16le", dst]

    result = run_ffmpeg(args, is_cancelled=is_cancelled)
    if result.returncode != 0:
        _log_failure(f"ffmpeg prepare {src}", args, result)
        tail = _process_tail(result)
        raise RuntimeError(f"ffmpeg failed while preparing \"{src}\":\n{tail}")

def resolve_pointer_targets(ptrs, song, field):
    song_ptrs = ptrs.get(song, None)
    if song_ptrs is None:
        return None
    if song_ptrs == {}:
        return []

    overrides = song_ptrs.get("overrides", {})
    if field in overrides:
        return [overrides[field]]

    direct_targets = song_ptrs.get("ptrs", {}).get(field, [])
    if direct_targets:
        return direct_targets

    # Some rows do not expose their own pointer list; borrow from another row
    # with the same original string value for this field.
    field_value = song_ptrs.get("strings", {}).get(field)
    for _, other in ptrs.items():
        if other is song_ptrs:
            continue
        if other.get("strings", {}).get(field) != field_value:
            continue
        candidate = other.get("ptrs", {}).get(field, [])
        if candidate:
            return candidate

    return None

def _game_bin_path(settings):
    return resolve_case_insensitive(os.path.join(settings["game"], "SOUND", "BURNOUTGLOBALDATA.BIN"))


def _game_bin_fingerprint(settings):
    bin_path = _game_bin_path(settings)
    stat = bin_path.stat()
    return {
        "bin_path": str(bin_path),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }


def pointer_meta_path(pointers_file):
    path = Path(pointers_file)
    return path.with_name(path.stem + ".meta.json")


def write_pointer_meta(settings, pointers_file):
    try:
        Platform.atomic_write_json(pointer_meta_path(pointers_file), _game_bin_fingerprint(settings), indent=2)
        return True
    except OSError:
        return False


def pointer_cache_matches_game(settings, pointers_file):
    if not os.path.isfile(pointers_file):
        return False
    try:
        current = _game_bin_fingerprint(settings)
    except OSError:
        return True
    meta_file = pointer_meta_path(pointers_file)
    if not os.path.isfile(meta_file):
        return False
    try:
        meta = json.loads(Path(meta_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        meta.get("bin_path") == current["bin_path"]
        and meta.get("size") == current["size"]
        and meta.get("mtime_ns") == current["mtime_ns"]
    )


def update_pointer_cache_after_apply(settings, pointers_file, ptrs, st):
    updated = False
    for song, entry in st.items():
        if not isinstance(entry, dict) or "strings" not in entry:
            continue
        ptr_entry = ptrs.get(song)
        if isinstance(ptr_entry, dict) and ptr_entry:
            ptr_entry["strings"] = dict(entry["strings"])
            updated = True
    if updated:
        try:
            Platform.atomic_write_json(pointers_file, ptrs, indent=2)
        except OSError:
            pass
    write_pointer_meta(settings, pointers_file)


def get_first_file(path):
    try:
        for entry in os.listdir(path):
            full_path = os.path.join(path, entry)
            if os.path.isfile(full_path):
                return full_path
        return None  # No files found
    except Exception as e:
        print(f"Error: {e}")
        return None

def load_pointers(settings, filename, set_progress=None):
    if set_progress: set_progress(0, "Loading data from files...")
    
    # Load JSON file
    with open(resource_path("defaults.json"), 'r', encoding='utf-8') as f:
        data = json.load(f)

    if set_progress: set_progress(5, "Extracting string data...")

    # Extract data vault
    if "game" in settings.keys() and os.path.isdir(settings["game"]):
        binLoc = resolve_case_insensitive(os.path.join(settings["game"], 'SOUND', 'BURNOUTGLOBALDATA.BIN'))
        tempLoc = Platform.work_dir() / 'globaldata'
        shutil.rmtree(tempLoc, ignore_errors=True)
        run_external([settings["yap"], 'e', str(binLoc), str(tempLoc)], "YAP extract (global data)")
    else:
        print("Failing out")
        if set_progress: set_progress(100, "Failed to find Burnout Paradise installation!")
        return

    if set_progress: set_progress(10, "Navigating string data...")

    # Create a navigator
    try:
        vaultLoc = resolve_case_insensitive(Path(tempLoc) / 'AttribSysVault')
    except FileNotFoundError:
        vaultLoc = Path(tempLoc) / 'AttribSysVault'
    vault_file = get_first_file(vaultLoc)
    if not vault_file:
        raise RuntimeError("YAP extract completed, but no AttribSysVault file was found.")
    navigator = HexNavigator(vault_file)

    # Find the pointer to strings
    navigator.seek(0x08)
    offset = navigator.read_uint32('<')
    print(offset)
    bin_size = navigator.read_uint32('<')
    print(bin_size)

    # now find the ptr base
    navigator.find("NrtP")
    ptr_base = navigator.loc()
    out = {}
    for s in data.keys():
        out[s] = {}

    if set_progress: set_progress(20, "Finding strings...")
    # start consuming tokens
    navigator.seek(offset)
    while (navigator.loc() < offset + bin_size):
        song_pos = navigator.loc()
        song = navigator.read_cstring()
        if song in data:
            match data[song]["type"]:
                case 0: # regular soundtrack
                    match data[song]["lock"]:
                        case 0: # no lock
                            stream_pos = navigator.loc()
                            stream = navigator.read_cstring()
                            artist_pos = navigator.loc()
                            artist = navigator.read_cstring()
                            album_pos = navigator.loc()
                            album = navigator.read_cstring()
                        case 1: # no album (FRICTION)
                            stream_pos = navigator.loc()
                            stream = navigator.read_cstring()
                            artist_pos = navigator.loc()
                            artist = navigator.read_cstring()
                            # check for the almighty empty string
                            temp_pos = navigator.loc()
                            album = navigator.read_cstring()
                            if album == data[song]["defaults"]["album"]:
                                album_pos = temp_pos
                            else:
                                album = ""
                                album_pos = 0
                                navigator.seek(temp_pos)
                        case 3: # artist/album sync
                            stream_pos = navigator.loc()
                            stream = navigator.read_cstring()
                            artist_pos = navigator.loc()
                            album_pos = navigator.loc()
                            artist = navigator.read_cstring()
                            album = artist
                        case 6: # stream/artist sync
                            stream_pos = navigator.loc()
                            artist_pos = navigator.loc()
                            stream = navigator.read_cstring()
                            artist = stream
                            album_pos = navigator.loc()
                            album = navigator.read_cstring()
                        case 7: # stream/artist/album sync
                            stream_pos = navigator.loc()
                            artist_pos = navigator.loc()
                            album_pos = navigator.loc()
                            stream = navigator.read_cstring()
                            artist = stream
                            album = stream
                        case 9: # song/album sync
                            stream_pos = navigator.loc()
                            stream = navigator.read_cstring()
                            artist_pos = navigator.loc()
                            artist = navigator.read_cstring()
                            album_pos = song_pos
                            album = song
                case 1: # burnout soundtrack
                    # get stream name
                    stream_pos = navigator.loc()
                    stream = navigator.read_cstring()
                    # save pos, check for more
                    temp_pos = navigator.loc()
                    artist = navigator.read_cstring()
                    if artist == data[song]["defaults"]["artist"]:
                        artist_pos = temp_pos
                    else:
                        artist = data[song]["defaults"]["artist"]
                        artist_pos = 0
                        navigator.seek(temp_pos)
                    temp_pos = navigator.loc()
                    album = navigator.read_cstring()
                    if album == data[song]["defaults"]["album"]:
                        album_pos = temp_pos
                    else:
                        album = data[song]["defaults"]["album"]
                        album_pos = 0
                        navigator.seek(temp_pos)
                case 2: # classical soundtrack
                    stream_pos = navigator.loc()
                    stream = navigator.read_cstring()
                    # save pos, check for artist
                    temp_pos = navigator.loc()
                    artist = navigator.read_cstring()
                    if artist == data[song]["defaults"]["artist"]:
                        artist_pos = temp_pos
                    else:
                        artist = data[song]["defaults"]["artist"]
                        artist_pos = 0
                        navigator.seek(temp_pos)
                    # check for the almighty empty string
                    temp_pos = navigator.loc()
                    album = navigator.read_cstring()
                    if album == data[song]["defaults"]["album"]:
                        album_pos = temp_pos
                    else:
                        album = data[song]["defaults"]["album"]
                        album_pos = 0
                        navigator.seek(temp_pos)
            out[song]["strings"] = {"title":song, "stream":stream, "artist":artist, "album":album}
            out[song]["locs"] = {"title":song_pos, "stream":stream_pos, "artist":artist_pos, "album":album_pos}
            # get pointers

            if set_progress: set_progress(60, "Finding pointers...")

            temp_pos = navigator.loc()
            for pos in [song_pos, stream_pos, artist_pos, album_pos]:
                if pos != 0:
                    prefix = bytes.fromhex('03 00 01 00')
                    pos_bytes = struct.pack('<I', pos - offset)
                    search_string = prefix + pos_bytes
                    locs = navigator.find_all(search_string, start=0, hex=True)
                    if pos == song_pos:
                        song_ptr = [loc + 4 for loc in locs]
                    if pos == stream_pos:
                        stream_ptr = [loc + 4 for loc in locs]
                    if pos == artist_pos:
                        artist_ptr = [loc + 4 for loc in locs]
                    if pos == album_pos:
                        album_ptr = [loc + 4 for loc in locs]
                else:
                    if pos == song_pos:
                        song_ptr = []
                    if pos == stream_pos:
                        stream_ptr = []
                    if pos == artist_pos:
                        artist_ptr = []
                    if pos == album_pos:
                        album_ptr = []
            navigator.seek(temp_pos)
            out[song]["ptrs"] = {"title":song_ptr, "stream":stream_ptr, "artist":artist_ptr, "album":album_ptr}
            # out[song]["source"] = ""

    if set_progress: set_progress(90, "Writing pointer data...")

    # Save the modified JSON back to file
    Platform.atomic_write_json(filename, out, indent=4, ensure_ascii=False)
    write_pointer_meta(settings, filename)

    navigator.close()
    if set_progress: set_progress(100, "Done!")


def _require_readable_file(path, label):
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(errno.ENOENT, f"{label} was not found", str(path))
    if not os.access(path, os.R_OK):
        raise PermissionError(errno.EACCES, f"{label} is not readable", str(path))
    return path


def _require_writable_file(path, label):
    path = _require_readable_file(path, label)
    if not os.access(path, os.W_OK):
        raise PermissionError(errno.EACCES, f"{label} is not writable", str(path))
    return path


def _require_writable_dir(path, label):
    path = Path(path)
    if not path.is_dir():
        raise FileNotFoundError(errno.ENOENT, f"{label} directory was not found", str(path))
    if not os.access(path, os.W_OK | os.X_OK):
        raise PermissionError(errno.EACCES, f"{label} directory is not writable", str(path))
    return path


def preflight_apply(settings, st):
    """Validate all game paths and source files before mutating anything."""
    game = (settings.get("game") or "").strip()
    if not game or not os.path.isdir(game):
        raise FileNotFoundError(errno.ENOENT, "Burnout Paradise installation folder was not found", str(game))
    yap = settings.get("yap") or ""
    if not yap or not os.path.isfile(yap) or not os.access(yap, os.X_OK):
        raise FileNotFoundError(errno.ENOENT, "YAP executable was not found or is not executable", str(yap))

    game_dir = Path(game)
    sound_dir = resolve_case_insensitive(game_dir / "SOUND")
    stream_dir = resolve_case_insensitive(sound_dir / "STREAMS")
    _require_writable_dir(sound_dir, "Game SOUND")
    _require_writable_dir(stream_dir, "Game STREAMS")

    bin_loc = resolve_case_insensitive(sound_dir / "BURNOUTGLOBALDATA.BIN")
    headers_loc = resolve_case_insensitive(stream_dir / "STREAMHEADERS.BUNDLE")
    _require_writable_file(bin_loc, "Game database (BURNOUTGLOBALDATA.BIN)")
    _require_writable_file(headers_loc, "Stream headers bundle (STREAMHEADERS.BUNDLE)")

    sources = {}
    sns_files = {}
    for song, entry in st.items():
        raw_source = entry.get("zip") or entry.get("source")
        if not raw_source:
            continue
        strings = entry.get("strings") or {}
        title = strings.get("title", song)
        try:
            source = resolve_soundtrack_source(raw_source)
        except ValueError as exc:
            raise RuntimeError(f"Song \"{title}\": {exc}") from None
        _require_readable_file(source, f"Source audio for {title}")
        sources[song] = source
        stream_name = str(strings.get("stream", "")).upper()
        if not stream_name:
            raise RuntimeError(f"Song \"{title}\" has a source file but no stream name.")
        sns_path = resolve_case_insensitive(stream_dir / f"{stream_name}.SNS")
        _require_writable_file(sns_path, f"Game stream {stream_name}.SNS")
        sns_files[song] = sns_path

    return {
        "bin_loc": bin_loc,
        "headers_loc": headers_loc,
        "sources": sources,
        "sns_files": sns_files,
    }


def _raise_partial(exc, changed_files):
    if changed_files:
        raise RuntimeError(
            f"{exc}\n\nAlready modified game files:\n"
            + "\n".join(changed_files)
            + "\n\nBackup files (.old) were created where applicable; use Unapply/Reset to restore them."
        ) from exc
    raise exc


def conversion_workers(settings, stream_names):
    count = len(stream_names)
    if count <= 0:
        return 1
    if len(set(stream_names)) != count:
        return 1
    override = (settings or {}).get("workers")
    if override is not None:
        try:
            wanted = int(override)
        except (TypeError, ValueError):
            wanted = 0
        if wanted > 0:
            return min(wanted, count)
    use_wine = (not Platform.is_windows()) and WineTools.looks_like_pe((settings or {}).get("audio", ""))
    if use_wine:
        return min(2, count)
    return min(max(1, (os.cpu_count() or 1) - 2), count)


def write_pointers(settings, soundtrack, pointers, set_progress=None):
    if not soundtrack:
        if set_progress: set_progress(100, "Nothing to apply.")
        return
    if set_progress: set_progress(0, "Loading data from files...")

    # Establish thread in case we want to cancel later
    thread = QThread.currentThread()
    
    with open(soundtrack, 'r', encoding='utf-8') as f:
        st = json.load(f)
    
    with open(pointers, 'r', encoding='utf-8') as f:
        ptrs = json.load(f)

    with open(resource_path("defaults.json"), 'r', encoding='utf-8') as f:
        data = json.load(f)

    if set_progress: set_progress(3, "Locating string data...")

    preflight = preflight_apply(settings, st)
    binLoc = preflight["bin_loc"]
    headersLoc = preflight["headers_loc"]
    preflight_sources = preflight["sources"]
    preflight_sns = preflight["sns_files"]
    tempLoc = Platform.work_dir() / 'globaldata'

    # get fresh strings vault
    shutil.rmtree(tempLoc, ignore_errors=True)
    run_external([settings["yap"], 'e', str(binLoc), str(tempLoc)], "YAP extract (global data)")

    # create navigator
    try:
        vaultLoc = resolve_case_insensitive(Path(tempLoc) / 'AttribSysVault')
    except FileNotFoundError:
        vaultLoc = Path(tempLoc) / 'AttribSysVault'
    vault_file = get_first_file(vaultLoc)
    if not vault_file:
        raise RuntimeError("YAP extract completed, but no AttribSysVault file was found.")
    navigator = HexNavigator(vault_file)

    if set_progress: set_progress(8, "Beginning data write...")

    # Find the pointer to strings
    navigator.seek(0x08)
    offset = navigator.read_uint32('<')
    to_convert = []

    # put a null character to give us space
    navigator.seek_end()
    navigator.write_bytes(b'\x00')

    steps = len(st.keys()) or 1
    step = 20 / steps
    count = 0
    written_pointers = []
    unresolved_pointer_fields = []
    for s in st.keys():
        print(f"writing data for {s}")
        if set_progress: set_progress(int((step * count) + 10), f"Writing strings for \"{st[s]['strings']['title']}\"...")
        # get defaults
        default = data[s]["defaults"]
        # if something differs between default and soundtrack, write it to the end of the vault and point the pointer to it
        for k in default.keys():
            if (st[s]["strings"][k] != default[k]):
                navigator.seek_end()
                loc = navigator.loc()
                # print("got eof " + str(loc))
                navigator.write_cstring(st[s]["strings"][k])
                pointer_targets = resolve_pointer_targets(ptrs, s, k)
                if pointer_targets is None:
                    unresolved_pointer_fields.append((s, k))
                    continue

                for x in pointer_targets:
                    if x not in written_pointers:
                        navigator.seek(x)
                        navigator.write_bytes((loc - offset).to_bytes(4, 'little'))
                        written_pointers.append(x)
        # add to conversion queue
        resolved_source = preflight_sources.get(s)
        if resolved_source:
            to_convert.append([str(resolved_source), st[s]["strings"]["stream"].upper(), s])
        count += 1

    if unresolved_pointer_fields:
        examples = ", ".join([f"{song}:{field}" for song, field in unresolved_pointer_fields[:4]])
        raise RuntimeError(
            "Could not apply some edited strings because pointer data is missing. "
            f"Missing fields: {examples}. "
            f"Delete \"{pointers}\" and reopen BPSS to regenerate pointers, then apply again."
        )

    if set_progress: set_progress(30, "Adjusting bin size...")

    # finally, adjust bin size
    navigator.seek_end()
    loc = navigator.loc()
    navigator.seek(0x0c)
    navigator.write_bytes((loc - offset).to_bytes(4, 'little'))
    # now everything is written, let's pack it up
    navigator.close()

    if set_progress: set_progress(35, "Packing bin...")

    changed_files = []
    # first turn the bin into bin.old if one doesn't exist already
    backupLoc = resolve_case_insensitive(Path(str(binLoc) + '.old'), allow_missing_leaf=True)
    try:
        if not os.path.exists(backupLoc):
            shutil.move(binLoc, backupLoc)
        changed_files.append(f"{binLoc} (backup: {backupLoc})")
        # create at the location of the bin
        run_external([settings["yap"], 'c', str(tempLoc), str(binLoc)], "YAP pack (global data)")
    except Exception as exc:
        _raise_partial(exc, changed_files)

    if set_progress: set_progress(40, "Unpacking stream headers...")

    # now that the song strings are written, let's convert the songs and update stream headers
    # start by unpacking streamheaders
    tempLoc = Platform.work_dir() / "streamheaders"
    shutil.rmtree(tempLoc, ignore_errors=True)
    run_external([settings["yap"], 'e', str(headersLoc), str(tempLoc)], "YAP extract (stream headers)")

    steps = len(to_convert) or 1
    step = (50 / steps)
    if to_convert:
        workers = conversion_workers(settings, [s[1] for s in to_convert])

        if set_progress: set_progress(45, f"Converting audio with {workers} threads...")

        cancel_check = thread.isInterruptionRequested
        with ThreadPoolExecutor(max_workers=workers) as executor:
            future_to_song = {
                executor.submit(
                    convertSong,
                    s[0],
                    s[1],
                    settings,
                    s[2],
                    data[s[2]],
                    is_cancelled=cancel_check,
                ): s
                for s in to_convert
            }
            converted = 0
            for future in as_completed(future_to_song):
                if thread.isInterruptionRequested():
                    if set_progress: set_progress(100, "Apply action canceled. Changes may be partially applied.")
                    return
                s = future_to_song[future]
                try:
                    future.result()
                except ConversionCancelled:
                    if set_progress: set_progress(100, "Apply action canceled. Changes may be partially applied.")
                    return
                except Exception as exc:
                    _raise_partial(exc, changed_files)
                converted += 1
                if set_progress:
                    set_progress(min(94, int((step * converted) + 45)), f"Converted \"{st[s[2]]['strings']['title']}\"...")

    count = 0
    for s in to_convert:
        if thread.isInterruptionRequested():
            if set_progress: set_progress(100, "Apply action canceled. Changes may be partially applied.")
            return
        try:
            if set_progress: set_progress(int((step * count) + 45), f"Updating \"{st[s[2]]['strings']['title']}\"...")
            # get the .snr file, then write those contents at 0x10 of the corresponding data file
            snr_path = stream_temp_paths(s[1])[1]
            dat_path = resolve_case_insensitive(
                Path(tempLoc) / "GenericRwacWaveContent" / (data[s[2]]["id"].upper() + ".dat")
            )
            # get snr data
            with open(snr_path, 'rb') as f:
                snr_data = f.read()
            dat_navigator = HexNavigator(dat_path)
            dat_navigator.seek(0x10)
            # write new length
            dat_navigator.write_bytes(snr_data)
            dat_navigator.close()

            # write original .sns to .old
            temp_sns_path = stream_temp_paths(s[1])[2]
            sns_path = preflight_sns[s[2]]
            backupSns = resolve_case_insensitive(Path(str(sns_path) + ".old"), allow_missing_leaf=True)
            if not os.path.exists(backupSns):
                shutil.move(sns_path, backupSns)
            changed_files.append(f"{sns_path} (backup: {backupSns})")
            # now slap the file into STREAMS
            shutil.copy(temp_sns_path, sns_path)
        except Exception as exc:
            _raise_partial(exc, changed_files)
        count += 1
    # write original streamheaders to .old
    # repack streamheaders
    if set_progress: set_progress(95, "Packing stream headers...")

    backupHeaders = resolve_case_insensitive(Path(str(headersLoc) + ".old"), allow_missing_leaf=True)
    try:
        if not os.path.exists(backupHeaders):
            shutil.move(headersLoc, backupHeaders)
        changed_files.append(f"{headersLoc} (backup: {backupHeaders})")
        run_external([settings["yap"], 'c', str(tempLoc), str(headersLoc)], "YAP pack (stream headers)")
    except Exception as exc:
        _raise_partial(exc, changed_files)

    # save edits to st too
    try:
        Platform.atomic_write_json(soundtrack, st, indent=4, ensure_ascii=False)
    except Exception as exc:
        _raise_partial(exc, changed_files)

    update_pointer_cache_after_apply(settings, pointers, ptrs, st)

    if set_progress: set_progress(100, "Done!")

def reset_files(settings, set_progress=None):
    changed = False
    if set_progress: set_progress(0, "Restoring strings...")

    # Establish thread in case we want to cancel later
    thread = QThread.currentThread()

    # search for restore .old files at locations we'd expect them
    if "game" in settings.keys() and os.path.isdir(settings["game"]):
        binLoc = resolve_case_insensitive(
            os.path.join(settings["game"], 'SOUND', 'BURNOUTGLOBALDATA.BIN'), allow_missing_leaf=True
        )
    else:
        if set_progress: set_progress(100, "Failed to find Burnout Paradise installation!")
        return

    backupLoc = resolve_case_insensitive(Path(str(binLoc) + '.old'), allow_missing_leaf=True)
    if os.path.exists(backupLoc):
        print(f"Restoring {binLoc}")
        shutil.move(backupLoc, binLoc)
        changed = True

    if set_progress: set_progress(10, "Restoring stream headers...")

    headersLoc = resolve_case_insensitive(
        os.path.join(settings["game"], "SOUND", "STREAMS", "STREAMHEADERS.BUNDLE"), allow_missing_leaf=True
    )
    backupHeaders = resolve_case_insensitive(Path(str(headersLoc) + ".old"), allow_missing_leaf=True)
    if os.path.exists(backupHeaders):
        print(f"Restoring {headersLoc}")
        shutil.move(backupHeaders, headersLoc)
        changed = True

    if set_progress: set_progress(20, "Scanning audio files...")

    # look for files
    snsLoc = resolve_case_insensitive(
        os.path.join(settings["game"], "SOUND", "STREAMS"), allow_missing_leaf=True
    )
    file_queue = []
    for dirpath, _, filenames in os.walk(snsLoc):
        for filename in filenames:
            if filename.endswith('.old'):
                if thread.isInterruptionRequested():
                    if set_progress: set_progress(100, "Reset action canceled. Changes may be partially applied.")
                    return
                original_name = filename[:-4]
                old_path = os.path.join(dirpath, filename)
                new_path = os.path.join(dirpath, original_name)
                if os.path.exists(new_path):
                    file_queue.append((old_path, new_path))

    step = 75 / (len(file_queue) or 1)
    count = 0
    for old_path, new_path in file_queue:
        if set_progress: set_progress(int((step * count) + 25), f"Restoring \"{new_path}\"...")
        print(f"Restoring {new_path}")
        shutil.move(old_path, new_path)
        changed = True
        count += 1

    end_message = "Done!" if changed else "Nothing to revert."
    if set_progress: set_progress(100, end_message)


def stream_temp_paths(stream):
    base = Platform.work_dir() / stream
    return base, Path(f"{base}.snr"), Path(f"{base}.sns")


def _stream_output_candidates(base):
    base = Path(base)
    parent = base.parent
    stem = base.name.casefold()
    snr_files = []
    sns_files = []
    if parent.is_dir():
        for entry in parent.iterdir():
            if not entry.is_file():
                continue
            name = entry.name.casefold()
            if name == f"{stem}.snr":
                snr_files.append(entry)
            elif name == f"{stem}.sns":
                sns_files.append(entry)
    return snr_files, sns_files


def cleanup_stream_outputs(base):
    base = Path(base)
    snr_files, sns_files = _stream_output_candidates(base)
    for entry in [*snr_files, *sns_files]:
        try:
            entry.unlink()
        except FileNotFoundError:
            pass


def find_sx_outputs(base):
    base = Path(base)
    snr_files, sns_files = _stream_output_candidates(base)
    if len(snr_files) > 1 or len(sns_files) > 1:
        names = ", ".join(str(p) for p in [*snr_files, *sns_files])
        raise RuntimeError(f"Ambiguous sx output files for \"{base.name}\": {names}")
    if not snr_files or not sns_files:
        missing = []
        if not snr_files:
            missing.append(f"{base.name}.snr")
        if not sns_files:
            missing.append(f"{base.name}.sns")
        raise RuntimeError(f"sx did not produce expected output files: {', '.join(missing)}")
    return snr_files[0], sns_files[0]


def _cache_copy(src, dst):
    src = Path(src)
    dst = Path(dst)
    if dst.exists():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=str(dst.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copy2(src, tmp_path)
        os.replace(tmp_path, dst)
        return True
    except OSError:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def convertSong(file, stream, settings, song, default=None, is_cancelled=None):
    if is_cancelled and is_cancelled():
        raise ConversionCancelled("Conversion canceled")
    source_path = require_path_rules(os.path.abspath(file), "Source file")
    work_dir = Platform.work_dir()
    base_path, temp_snr_path, temp_sns_path = stream_temp_paths(stream)
    temp_path = os.path.abspath(str(base_path))
    sx_path = os.path.abspath(settings["audio"])
    temp_snr = str(temp_snr_path)
    temp_sns = str(temp_sns_path)
    temp_pre = temp_path + "_pre.wav"
    sx_cache_dir = Platform.sx_cache_dir()

    os.makedirs(os.path.dirname(temp_path), exist_ok=True)
    os.makedirs(sx_cache_dir, exist_ok=True)
    cleanup_stream_outputs(base_path)
    if os.path.exists(temp_pre):
        try:
            os.remove(temp_pre)
        except OSError:
            pass

    # figure out whether we should match this slot's stock sample rate / loudness
    default = default or {}
    target_samplerate = default.get("samplerate") if settings.get("match", True) else None
    target_lufs = (TARGET_LUFS_CLASSICAL if song.startswith("$") else TARGET_LUFS) if settings.get("normalize", True) else None
    needs_prep = bool(target_samplerate) or target_lufs is not None

    # account for sx cache
    source_hash = hash_file(source_path)
    if needs_prep:
        source_hash = hashlib.sha256(f"{source_hash}|{target_samplerate}|{target_lufs}".encode()).hexdigest()
    cached_snr = os.path.join(sx_cache_dir, source_hash + ".snr")
    cached_sns = os.path.join(sx_cache_dir, source_hash + ".sns")

    if os.path.exists(cached_snr) and os.path.exists(cached_sns):
        shutil.copy2(cached_snr, temp_snr)
        shutil.copy2(cached_sns, temp_sns)
        return
    sx_input = source_path
    output_base = base_path
    cleanup_paths = []
    staged_output = False
    try:
        if needs_prep:
            validate_ffmpeg()
            mix_audio(source_path, temp_pre, target_samplerate, target_lufs, is_cancelled=is_cancelled)
            sx_input = temp_pre

        use_wine = (not Platform.is_windows()) and WineTools.looks_like_pe(sx_path)
        if use_wine:
            prep = WineTools.prepare_sx_invocation(sx_input, temp_path)
            output_base = Path(prep["output_base"])
            cleanup_paths = list(prep.get("cleanup", []))
            staged_output = bool(prep.get("staged_output"))
            if staged_output:
                cleanup_stream_outputs(output_base)
            input_arg = prep["input_windows"]
            output_arg = prep["output_windows"]
            cmd = [prep["wine"], sx_path]
            env = prep["env"]
        else:
            input_arg = sx_input
            output_arg = temp_path
            cmd = [sx_path]
            env = None

        command = cmd + [
            '-sndplayer',
            '-ealayer3_int',
            '-vbr100',
            '-playlocstream',
            input_arg,
            f"-={output_arg}",
        ]
        try:
            result = _run_cancellable(
                command,
                is_cancelled=is_cancelled,
                env=env,
                timeout=settings.get("sx_timeout"),
            )
        except subprocess.TimeoutExpired:
            if use_wine:
                WineTools.raise_sx_failure(
                    command,
                    -1,
                    "",
                    "",
                    sx_path=sx_path,
                    prefix=prep.get("prefix"),
                    timed_out=True,
                )
            raise RuntimeError(
                f"sx conversion timed out while converting \"{os.path.basename(source_path)}\"."
            ) from None
        if result.returncode != 0:
            if use_wine:
                WineTools.raise_sx_failure(
                    command,
                    result.returncode,
                    result.stdout,
                    result.stderr,
                    sx_path=sx_path,
                    prefix=prep.get("prefix"),
                )
            _log_failure("sx convert", command, result)
            raise RuntimeError(
                f"sx failed with exit code {result.returncode} while converting \"{os.path.basename(source_path)}\"."
            )
    except BaseException:
        if staged_output:
            cleanup_stream_outputs(output_base)
        raise
    finally:
        if os.path.exists(temp_pre):
            try:
                print()
                os.remove(temp_pre)
            except OSError:
                pass
        for cleanup_path in cleanup_paths:
            try:
                Path(cleanup_path).unlink(missing_ok=True)
            except OSError:
                pass

    if not os.path.exists(temp_snr) or not os.path.exists(temp_sns):
        try:
            actual_snr, actual_sns = find_sx_outputs(output_base)
            if actual_snr != temp_snr_path:
                shutil.move(str(actual_snr), str(temp_snr_path))
            if actual_sns != temp_sns_path:
                shutil.move(str(actual_sns), str(temp_sns_path))
        except RuntimeError as exc:
            if staged_output:
                cleanup_stream_outputs(output_base)
            raise RuntimeError(
                f"sx did not produce expected output for \"{os.path.basename(source_path)}\": {exc}. "
                "Try a shorter path or placing the file in a directory without any special characters."
            ) from None
    if staged_output:
        cleanup_stream_outputs(output_base)

    if not os.path.exists(temp_snr) or not os.path.exists(temp_sns):
        raise RuntimeError(
            f"sx did not produce expected output for \"{os.path.basename(source_path)}\". "
            "Try a shorter path or placing the file in a directory without any special characters."
        )

    _cache_copy(temp_snr, cached_snr)
    _cache_copy(temp_sns, cached_sns)
    

def export_files(settings, filename, export_path, set_progress=None):
    if set_progress: set_progress(0, "Exporting soundtrack...")
    with zipfile.ZipFile(export_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(filename, os.path.basename(filename))

        if set_progress: set_progress(10, "Loading paths...")

        with open(filename, 'r', encoding='utf-8') as f:
            st = json.load(f)

        step = 90 / (len(st.keys()) or 1)
        count = 0
        for s in st.keys():
            if set_progress: set_progress(int((step * count) + 10), f"Exporting \"{st[s]['strings']['title']}\"...")
            raw_source = st[s].get("zip") or st[s].get("source")
            if raw_source:
                try:
                    source_path = resolve_soundtrack_source(raw_source)
                except ValueError as exc:
                    raise RuntimeError(f"Song \"{st[s]['strings']['title']}\": {exc}") from None
                z.write(str(source_path), os.path.basename(str(source_path)))
            count += 1

        if set_progress: set_progress(100, "Done!")