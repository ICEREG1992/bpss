import sys
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from PyQt5.QtCore import Qt, QObject, QThread, pyqtSignal
from PyQt5.QtWidgets import (
    QApplication, QDialog, QLabel, QLineEdit, QPushButton, QCheckBox,
    QFileDialog, QHBoxLayout, QVBoxLayout, QDialogButtonBox, QMessageBox
)
from PyQt5.QtGui import QIcon
from Helpers import resource_path, coerce_bool
import Platform
import SteamDetect
import SxSelfTest


def _default_app_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def find_initial_sx_path(base_dir=None, workspace_dir=None):
    base = Path(base_dir) if base_dir is not None else _default_app_dir()
    workspace = Path(workspace_dir) if workspace_dir is not None else base.parent
    candidates = []
    override = os.environ.get("BPSS_SX_PATH", "")
    if override:
        candidates.append(Path(override).expanduser())
    if Platform.is_windows():
        candidates.extend([Path.cwd() / "sx.exe", base / "sx.exe"])
    else:
        candidates.extend([base / "sx.exe", base / "bin" / "sx.exe", workspace / "sx.exe"])
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


def validate_yap_executable(path) -> tuple[bool, str]:
    if not path:
        return False, "YAP path is empty."
    exe = Path(path).expanduser()
    if not exe.is_file():
        return False, f"YAP executable was not found: {exe}"
    if not os.access(exe, os.X_OK):
        return False, f"YAP path is not executable: {exe}"
    try:
        proc = subprocess.run(
            [str(exe), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            **Platform.hidden_process_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"Could not run YAP --help for {exe}: {exc}"
    if proc.returncode != 0:
        detail = " ".join(((proc.stderr or proc.stdout or "").split()))[-300:]
        return False, f"YAP --help failed for {exe} (exit code {proc.returncode}). {detail}".strip()
    return True, ""


def find_initial_yap_path(base_dir=None, workspace_dir=None):
    base = Path(base_dir) if base_dir is not None else _default_app_dir()
    workspace = Path(workspace_dir) if workspace_dir is not None else base.parent
    if Platform.is_windows():
        if (Path.cwd() / "YAP.exe").is_file() and (Path.cwd() / "Qt6Core.dll").is_file():
            return (Path.cwd() / "YAP.exe").resolve()
        if (Path.cwd() / "YAP" / "YAP.exe").is_file() and (Path.cwd() / "YAP" / "Qt6Core.dll").is_file():
            return (Path.cwd() / "YAP" / "YAP.exe").resolve()
        return None
    candidates = []
    override = os.environ.get("BPSS_YAP_PATH", "")
    if override:
        candidates.append(Path(override).expanduser())
    candidates.extend(
        [
            base / "bin" / "YAP",
            base / "YAP",
            workspace / "YAP" / "build" / "YAP",
            workspace / "YAP" / "build" / "Release" / "YAP",
        ]
    )
    which_yap = shutil.which("YAP")
    if which_yap:
        candidates.append(Path(which_yap))
    for candidate in candidates:
        ok, _error = validate_yap_executable(candidate)
        if ok:
            return candidate.resolve()
    return None


def normalize_settings_path(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    return os.path.normpath(os.path.abspath(os.path.expanduser(text)))


def _is_thread_running(thread) -> bool:
    if thread is None:
        return False
    try:
        return bool(thread.isRunning())
    except RuntimeError:
        return False


def run_dependency_check(script_path=None, timeout=120) -> dict:
    script = (
        Path(script_path)
        if script_path is not None
        else Path(__file__).resolve().parent.parent / "scripts" / "check_deps.py"
    )
    if not script.is_file():
        return {"ok": False, "results": [], "error": f"Dependency checker not found: {script}"}
    try:
        proc = subprocess.run(
            [sys.executable, str(script), "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **Platform.hidden_process_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "results": [], "error": str(exc)}
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        detail = (proc.stderr or proc.stdout or "").strip()[-500:]
        return {
            "ok": False,
            "results": [],
            "error": f"Dependency checker returned invalid JSON: {detail}",
        }
    if not isinstance(payload, dict):
        return {"ok": False, "results": [], "error": "Dependency checker returned unexpected output."}
    payload.setdefault("ok", proc.returncode == 0)
    payload["returncode"] = proc.returncode
    return payload


def format_dependency_summary(payload: dict) -> str:
    results = payload.get("results") or []
    if payload.get("error") and not results:
        return f"Dependency check could not run: {payload['error']}"
    failed = [r for r in results if r.get("status") == "FAIL" and r.get("required", True)]
    warnings = [r for r in results if r.get("status") == "WARN" and r.get("required", True)]
    if payload.get("ok") and not warnings:
        return "All required dependencies passed."
    lines = ["All required dependencies passed." if payload.get("ok") else "Required dependencies are missing or failed:"]
    for result in failed + warnings:
        marker = "FAIL" if result.get("status") == "FAIL" else "WARN"
        lines.append(f"- [{marker}] {result.get('name', 'Unknown')}: {result.get('detail', '')}")
        if result.get("hint"):
            lines.append(f"  Fix: {result['hint']}")
    return "\n".join(lines)


class SetupCheckWorker(QObject):
    finished = pyqtSignal(object)

    def __init__(self, kind, audio_path=""):
        super().__init__()
        self.kind = kind
        self.audio_path = audio_path

    def run(self):
        try:
            if self.kind == "deps":
                result = run_dependency_check()
            else:
                result = SxSelfTest.run_sx_self_test({"audio": self.audio_path})
        except Exception as exc:
            result = {"ok": False, "message": str(exc), "results": [], "error": str(exc)}
        result["_kind"] = self.kind
        self.finished.emit(result)


class SettingsDialog(QDialog):
    def __init__(self, first=False):
        super().__init__()

        self.first = first
        window_title = "First Time Setup" if first else "Settings"
        self.setWindowTitle(window_title)
        self.setWindowIcon(QIcon(resource_path("media/bpss.png")))
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)

        self.settings = self.load_settings()
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout()

        self.control_height = QPushButton("Close").sizeHint().height()

        self.warn_disambiguation_checkbox = QCheckBox("Warn when disambiguating locked cells")
        self.warn_disambiguation_checkbox.setChecked(self.settings.get("warn", True))
        self.cut_songs_checkbox = QCheckBox("Use Cut Songs in BPR Mod")
        self.cut_songs_checkbox.setChecked(self.settings.get("mod", False))
        self.match_checkbox = QCheckBox("Match sample rate")
        self.match_checkbox.setChecked(self.settings.get("match", True))
        self.normalize_checkbox = QCheckBox("Normalize loudness")
        self.normalize_checkbox.setChecked(self.settings.get("normalize", True))

        if self.first:
            self.warn_disambiguation_checkbox.hide()
            self.cut_songs_checkbox.hide()
            self.match_checkbox.hide()
            self.normalize_checkbox.hide()
        else:
            self.clear_cache_button = QPushButton("Clear SX Cache")
            self.clear_cache_button.setFixedWidth(120)
            self.clear_cache_button.setMinimumHeight(self.control_height)
            self.clear_cache_button.clicked.connect(self.clear_sx_cache)
        
        # Build layout

        self.burnout_path = self.create_dir_selector(
            "Burnout Paradise Installation Path", "game", layout, detect_func=self.detect_game_path
        )
        self.soundx_path = self.create_file_selector("EA SoundXchange Path", "audio", layout)
        self.yap_path = self.create_file_selector("YAP Path", "yap", layout)

        layout.addSpacing(10)
        
        layout.addWidget(self.warn_disambiguation_checkbox)
        layout.addWidget(self.cut_songs_checkbox)

        audio_row = QHBoxLayout()
        audio_row.addWidget(self.match_checkbox)
        audio_row.addWidget(self.normalize_checkbox)
        audio_row.addStretch()
        layout.addLayout(audio_row)

        if not self.first:
            button_layout = QHBoxLayout()
            button_layout.addStretch()
            button_layout.addWidget(self.clear_cache_button)
            layout.addLayout(button_layout)

        if not Platform.is_windows():
            setup_layout = QHBoxLayout()
            self.check_deps_button = QPushButton("Check Dependencies")
            self.test_sx_button = QPushButton("Test sx Conversion")
            for button in (self.check_deps_button, self.test_sx_button):
                button.setMinimumHeight(self.control_height)
                setup_layout.addWidget(button)
            self.check_deps_button.clicked.connect(self.start_dependency_check)
            self.test_sx_button.clicked.connect(self.start_sx_self_test)
            layout.addLayout(setup_layout)
            self.setup_status_label = QLabel("")
            self.setup_status_label.setWordWrap(True)
            layout.addWidget(self.setup_status_label)
            self._setup_thread = None
            self._setup_worker = None
        layout.addStretch()
        # OK and Cancel buttons
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.save_and_accept)
        buttons.rejected.connect(self.reject)
        for button in buttons.buttons():
            button.setMinimumHeight(self.control_height)
        layout.addWidget(buttons)

        # For first time run, right before we set the layout, see if sx or YAP are in place
        if self.first:
            sx_path = find_initial_sx_path()
            if sx_path:
                self.soundx_path.setText(str(sx_path))
            yap_path = find_initial_yap_path()
            if yap_path:
                self.yap_path.setText(str(yap_path))
        if not self.game_input.text().strip():
            detected_game = SteamDetect.find_burnout_installation()
            if detected_game:
                self.game_input.setText(str(detected_game))
        elif not Platform.is_windows() and hasattr(self, "setup_status_label"):
            detected_game = SteamDetect.find_burnout_installation()
            if detected_game and normalize_settings_path(self.game_input.text()) != str(detected_game.resolve()):
                self.setup_status_label.setText(
                    f"Detected another Steam installation at {detected_game}. Click Detect to use it."
                )
        self.setLayout(layout)

        # Let the layout decide the height
        self.setFixedSize(450, self.sizeHint().height())

    def _set_setup_buttons_enabled(self, enabled):
        if hasattr(self, "check_deps_button"):
            self.check_deps_button.setEnabled(enabled)
            self.test_sx_button.setEnabled(enabled)

    def _start_setup_check(self, kind, audio_path=""):
        if _is_thread_running(self._setup_thread):
            return
        if self._setup_thread is not None:
            self._setup_thread = None
            self._setup_worker = None
        self._set_setup_buttons_enabled(False)
        self.setup_status_label.setText(
            "Checking dependencies..." if kind == "deps" else "Testing sx conversion..."
        )
        thread = QThread(self)
        worker = SetupCheckWorker(kind, audio_path)
        self._setup_thread = thread
        self._setup_worker = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_setup_finished)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_setup_thread_finished)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _on_setup_thread_finished(self):
        self._setup_thread = None
        self._setup_worker = None

    def start_dependency_check(self):
        self._start_setup_check("deps")

    def start_sx_self_test(self):
        audio_path = normalize_settings_path(self.audio_input.text())
        self._start_setup_check("sx", audio_path)

    def _on_setup_finished(self, result):
        self._set_setup_buttons_enabled(True)
        kind = result.get("_kind")
        if kind == "deps":
            summary = format_dependency_summary(result)
            self.setup_status_label.setText(
                "All required dependencies are available." if result.get("ok") else "Dependency check found issues - see details."
            )
            if result.get("ok"):
                QMessageBox.information(self, "Setup Check", summary)
            else:
                QMessageBox.warning(self, "Setup Check", summary)
        else:
            ok = bool(result.get("ok"))
            message = result.get("message") or ("sx conversion self-test succeeded." if ok else "sx conversion self-test failed.")
            self.setup_status_label.setText(
                "sx conversion self-test passed." if ok else "sx conversion self-test failed - see details."
            )
            if ok:
                QMessageBox.information(self, "sx Conversion Test", message)
            else:
                QMessageBox.warning(self, "sx Conversion Test", message)

    def closeEvent(self, event):
        if _is_thread_running(getattr(self, "_setup_thread", None)):
            self.setup_status_label.setText("A setup check is still running; please wait for it to finish.")
            event.ignore()
            return
        super().closeEvent(event)

    def detect_game_path(self):
        found = SteamDetect.find_burnout_installation()
        if found:
            self.game_input.setText(str(found))
            if hasattr(self, "setup_status_label"):
                self.setup_status_label.setText(f"Detected game at {found}")
        else:
            QMessageBox.warning(
                self,
                "Burnout Paradise Not Found",
                "Could not find a Steam installation of Burnout Paradise in regular or Flatpak Steam libraries.\n\n"
                "Browse to the game installation folder manually instead.",
            )

    def create_dir_selector(self, label_text, key, parent_layout, detect_func=None):
        label = QLabel(label_text)
        line_edit = QLineEdit(self.settings.get(key, ""))
        line_edit.setMinimumHeight(self.control_height)
        browse_button = QPushButton("Browse")
        browse_button.setMinimumHeight(self.control_height)

        def browse():
            start_path = line_edit.text() or "."
            path = QFileDialog.getExistingDirectory(self, f"Select {label_text}", start_path)
            if path:
                line_edit.setText(path)

        browse_button.clicked.connect(browse)

        hbox = QHBoxLayout()
        hbox.addWidget(line_edit)
        if detect_func is not None:
            detect_button = QPushButton("Detect")
            detect_button.setMinimumHeight(self.control_height)
            detect_button.clicked.connect(detect_func)
            hbox.addWidget(detect_button)
        hbox.addWidget(browse_button)

        parent_layout.addWidget(label)
        parent_layout.addLayout(hbox)

        # Store reference for saving later
        setattr(self, f"{key}_input", line_edit)
        return line_edit

    def create_file_selector(self, label_text, key, parent_layout):
        label = QLabel(label_text)
        line_edit = QLineEdit(self.settings.get(key, ""))
        line_edit.setMinimumHeight(self.control_height)
        browse_button = QPushButton("Browse")
        browse_button.setMinimumHeight(self.control_height)

        def browse():
            start_path = line_edit.text() or "."
            path, _ = QFileDialog.getOpenFileName(self, f"Select {label_text}", start_path)
            if path:
                line_edit.setText(path)

        browse_button.clicked.connect(browse)

        hbox = QHBoxLayout()
        hbox.addWidget(line_edit)
        hbox.addWidget(browse_button)

        parent_layout.addWidget(label)
        parent_layout.addLayout(hbox)

        # Store reference for saving later
        setattr(self, f"{key}_input", line_edit)
        return line_edit

    def load_settings(self):
        Platform.migrate_legacy_settings()
        settings_file = Platform.settings_path()
        if os.path.exists(settings_file):
            with open(settings_file, "r", encoding="utf-8") as f:
                settings = json.load(f)
                settings["warn"] = coerce_bool(settings.get("warn", True), default=True)
                settings["mod"] = coerce_bool(settings.get("mod", False), default=False)
                settings["actions"] = coerce_bool(settings.get("actions", False), default=False)
                settings["match"] = coerce_bool(settings.get("match", True), default=True)
                settings["normalize"] = coerce_bool(settings.get("normalize", True), default=True)
                return settings
        return {}

    def clear_sx_cache(self):
        cache_dir = Platform.sx_cache_dir()
        result = QMessageBox.question(
            self,
            "Clear SX Cache",
            "Are you sure you want to clear the SX conversion cache?\n\n"
            f"Location:\n{cache_dir}\n\n"
            "This will free disk space, but will cause subsequent apply operations to take longer "
            "(until the cache is rebuilt).\n\nThis action can not be undone!",
            QMessageBox.Yes | QMessageBox.Cancel,
            QMessageBox.Cancel
        )
        if result != QMessageBox.Yes:
            return

        try:
            if cache_dir.is_dir():
                shutil.rmtree(cache_dir)
                QMessageBox.information(
                    self,
                    "SX Cache Cleared",
                    f"SX conversion cache was cleared.\n\nPath:\n{cache_dir}",
                )
            else:
                QMessageBox.information(
                    self,
                    "SX Cache",
                    f"No SX cache folder was found.\n\nPath:\n{cache_dir}",
                )
        except Exception as e:
            if isinstance(e, OSError):
                detail, _ = Platform.describe_os_error(e, "Clear Cache")
            else:
                detail = str(e)
            QMessageBox.critical(
                self,
                "Clear Cache Failed",
                f"Could not clear SX cache.\n\nPath:\n{cache_dir}\n\n{detail}",
            )

    def save_and_accept(self):
        # (key, label shown to the user, normalized value, check that the path really exists)
        game_path = normalize_settings_path(self.game_input.text())
        audio_path = normalize_settings_path(self.audio_input.text())
        yap_path = normalize_settings_path(self.yap_input.text())
        paths = [
            ("game", "Burnout Paradise Installation Path", game_path, os.path.isdir),
            ("audio", "EA SoundXchange Path", audio_path, os.path.isfile),
            ("yap", "YAP Path", yap_path, os.path.isfile),
        ]

        missing = [label for _, label, value, _ in paths if not value]
        if missing:
            QMessageBox.warning(
                self,
                "Missing Input",
                "Please fill in all required paths:\n\n" + "\n".join(missing),
            )
            return

        not_found = [label for _, label, value, exists in paths if not exists(value)]
        if not_found:
            QMessageBox.warning(
                self,
                "Path Not Found",
                "These paths could not be found:\n\n" + "\n".join(not_found),
            )
            return

        yap_ok, yap_error = validate_yap_executable(yap_path)
        if not yap_ok:
            QMessageBox.warning(
                self,
                "Invalid YAP Executable",
                f"The selected YAP path could not be used:\n\n{yap_error}",
            )
            return

        self.game_input.setText(game_path)
        self.audio_input.setText(audio_path)
        self.yap_input.setText(yap_path)
        for key, _, value, _ in paths:
            self.settings[key] = value
        self.settings["warn"] = self.warn_disambiguation_checkbox.isChecked()
        self.settings["mod"] = self.cut_songs_checkbox.isChecked()
        self.settings["match"] = self.match_checkbox.isChecked()
        self.settings["normalize"] = self.normalize_checkbox.isChecked()
        # Retain existing optional fields if they exist
        self.settings.setdefault("prev", "")
        self.settings.setdefault("actions", False)

        Platform.atomic_write_json(Platform.settings_path(), self.settings, indent=4)

        self.accept()
