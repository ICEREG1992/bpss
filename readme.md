# BPSS
Burnout Paradise Song Switcher. Easy-to-use GUI for modifying song data and audio for Burnout Paradise. Works for both Remastered and The Ultimate Box.

![Screenshot of BPSS software](image.png)

Requires [sx](https://burnout.wiki/wiki/Sounds_(Burnout_Paradise)) and [YAP](https://github.com/burninrubber0/YAP).

## How to Setup
Just point BPSS at your install folder for Burnout Paradise, your sx.exe file, and your YAP executable.

If you are on Windows 8.1 or earlier, please install the [Visual Studio 2015 C++ Redistributable](https://www.microsoft.com/en-gb/download/details.aspx?id=48145).

### Linux setup (Debian and Arch)

On Linux, `YAP` is built natively, `ffmpeg` is the system binary, and the Windows `sx.exe` is run through Wine. BPSS keeps its configuration, caches, and work files under the XDG directories (`~/.config/bpss`, `~/.local/share/bpss`, and `~/.cache/bpss`) instead of the current working directory.

1. Install [uv](https://docs.astral.sh/uv/) and the system tools for your distribution:

   - Debian/Ubuntu:
     ```bash
     sudo apt install python3 ffmpeg wine wine64 cmake g++ make qt6-base-dev \
       libgl1 libxkbcommon-x11-0 libxcb-xinerama0 libegl1
     ```
     If `sx.exe` is 32-bit (the commonly distributed build is PE i386), enable 32-bit support:
     ```bash
     sudo dpkg --add-architecture i386
     sudo apt update
     sudo apt install wine32:i386
     ```
   - Arch:
     ```bash
     sudo pacman -S ffmpeg wine cmake base-devel qt6-base libgl libxkbcommon-x11 libxcb
     ```
     If `sx.exe` is 32-bit, enable the `multilib` repository in `/etc/pacman.conf` and install the 32-bit Wine package.
   - Optional: install `winetricks` if `sx.exe` reports a missing Microsoft Visual C++ runtime DLL. BPSS does not download DLLs or run winetricks without your confirmation.

2. Build native YAP by following [YAP's Linux build instructions](../YAP/README.md). Put the resulting binary at `../YAP/build/YAP` (auto-detected), `bpss/bin/YAP`, or point BPSS at it in Settings or with `BPSS_YAP_PATH`.

   On Linux, BPSS searches regular Steam libraries (`~/.steam/steam`, `~/.local/share/Steam`), Flatpak Steam libraries (`~/.var/app/com.valvesoftware.Steam/...`), and any libraries listed in `libraryfolders.vdf`, then prefills the game path when the field is empty. Use the **Detect** button in Settings to search again.

3. Run the setup script. It automates the non-root parts (uv-managed Python 3.12, `.venv`, `uv sync --frozen`, XDG directories), shows the exact Debian/Arch package command for anything missing, and asks before running `sudo`:

   ```bash
   ./scripts/setup-linux.sh
   ```

   Useful options: `--no-sudo` (never prompt for package installation) and `--check-only` (only run the read-only dependency checker).

4. Check dependencies at any time with the standalone, read-only checker:

   ```bash
   ./scripts/check-linux.sh
   ./scripts/check-linux.sh --json
   ```

   It verifies `uv`, the pinned Python 3.12 interpreter, `uv.lock`, the frozen virtualenv and import probes, the offscreen Qt startup test, `ffmpeg` plus the `loudnorm`/`alimiter`/`asoftclip` filters, Wine tools, `sx.exe` bitness, native `YAP --help`, and XDG/Wine-prefix writability. It returns a nonzero exit status when a required dependency is missing.

5. Launch BPSS with:

   ```bash
   ./run.sh
   ```

   The launcher runs `uv sync --frozen`, runs the dependency checker, and starts BPSS from `.venv`. If Qt cannot load its platform plugin it retries once with `QT_QPA_PLATFORM=xcb`.

In Settings, use **Check Dependencies** and **Test sx Conversion** to validate the setup from the GUI. The self-test generates a tiny WAV with Python's `wave` module, runs it through the configured `sx.exe` (using Wine when appropriate), and reports actionable diagnostics: missing MSVC runtime DLLs, missing 32-bit Wine support, broken prefixes, display failures, timeouts, or generic sx errors. Diagnostics and full logs are written under `~/.cache/bpss/logs/` (`wine_sx.log`, `sx_selftest.log`, `process.log`, `wine_setup.log`).

Wine details:

- The managed prefix defaults to `~/.local/share/bpss/wineprefix` (override with `BPSS_WINEPREFIX`). BPSS initializes it once with `wineboot` under a lock, using `WINEDEBUG=-all` and `WINEDLLOVERRIDES=mscoree,mshtml=`.
- On Linux, PE `sx.exe` paths are translated with `winepath -w`. If a path has characters or a length that sx/Windows may reject, BPSS stages a short ASCII-safe copy in the XDG work directory and cleans it up afterwards.
- Parallel Wine conversions default to 2 workers; set `"workers"` in `settings.json` to override, or BPSS serializes duplicate stream names automatically.
- The Wine prefix is never deleted automatically. If it is corrupt, move it aside for diagnosis and rerun setup.

Before pressing **Apply**, make sure Burnout Paradise is closed. Apply creates `.old` backups before replacing game files, and **Unapply**/**Reset** restore them. Test against a copied game directory first if you want extra safety.

> NOTE: If EA launcher does not open, regenerating the compdata directory (by doing `rm -rf ~/.var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps/compatdata/1238080` or an equivalent command), and then verifying the integrity of files seems to force it to be reinstalled.

### Windows setup

Point BPSS at your install folder, `sx.exe`, and `YAP.exe` as before. The Windows executable still bundles `ffmpeg.exe` next to `BPSS.py`.

## How to Use
Make your desired soundtrack changes in the table, save it to a file, then press Apply to apply those changes to your game. Press Unapply to revert all changes, and Reset to reset the table back to defaults, or to your currently loaded file.

BPSS supports the same formats as sx, which includes .wav, .aiff, and .mp3 (mpga), and maybe others. **.ogg, .flac, and .mp3 (mp4a) are NOT supported.**

Cells with matching background colors are **synced**, which means they use the same string variable. To edit them separately, first **disambiguate** the cell by telling BPSS which instance of the string each cell is. You can disambiguate locked cells (not in the stream column) too, at the risk of crashing.

## How to build

BPSS uses [uv](https://docs.astral.sh/uv/) with a pinned Python 3.12 interpreter (`.python-version`) and a committed `uv.lock`. `pyproject.toml` and `uv.lock` are the single source of truth for Python dependencies.

Sync the frozen environment:

```bash
uv sync --frozen
```

On Linux, run `./scripts/setup-linux.sh` once to set up the environment, then launch with `./run.sh`.

### Windows executable

On Windows, install the build dependency group and build with PyInstaller. Download a Win64 FFMPEG binary from [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds) and put `ffmpeg.exe` next to `BPSS.py` first:

```bash
uv sync --frozen --group build
uv run --frozen --no-sync --group build pyinstaller BPSS.spec
```

To add or update Python dependencies, edit `pyproject.toml` and run `uv lock`, then verify with `uv lock --check` and commit the updated `uv.lock`.

### Linux paths and overrides

- Config: `$XDG_CONFIG_HOME/bpss/settings.json`
- Data/pointer caches/extracted soundtracks: `$XDG_DATA_HOME/bpss`
- SX cache, work files, logs, Wine staging: `$XDG_CACHE_HOME/bpss`
- Wine prefix: `$XDG_DATA_HOME/bpss/wineprefix` or `BPSS_WINEPREFIX`
- Optional tool overrides: `BPSS_SX_PATH`, `BPSS_YAP_PATH`, `BPSS_FFMPEG_PATH`
- For tests/isolated runs: `BPSS_CONFIG_DIR`, `BPSS_DATA_DIR`, `BPSS_CACHE_DIR`

Legacy `settings.json`, pointer JSON files, and `soundtracks/` from the old working-directory layout are migrated into the XDG directories on startup without overwriting existing XDG state. Windows keeps the original working-directory-relative layout.
