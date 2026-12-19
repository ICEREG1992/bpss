import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BPSS_DIR = Path(__file__).resolve().parent.parent
if str(BPSS_DIR) not in sys.path:
    sys.path.insert(0, str(BPSS_DIR))

from dialogs import Settings


class SettingsDetectionTests(unittest.TestCase):
    def test_find_initial_sx_path_linux_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "bpss"
            workspace = Path(tmp)
            base.mkdir()
            sx = workspace / "sx.exe"
            sx.write_bytes(b"MZ")
            with mock.patch.object(Settings.Platform, "is_windows", return_value=False), mock.patch.dict(
                os.environ, {"BPSS_SX_PATH": ""}, clear=False
            ):
                self.assertEqual(Settings.find_initial_sx_path(base, workspace), sx.resolve())
            sx.unlink()
            (base / "bin").mkdir()
            local = base / "bin" / "sx.exe"
            local.write_bytes(b"MZ")
            with mock.patch.object(Settings.Platform, "is_windows", return_value=False), mock.patch.dict(
                os.environ, {"BPSS_SX_PATH": ""}, clear=False
            ):
                self.assertEqual(Settings.find_initial_sx_path(base, workspace), local.resolve())

    def test_validate_yap_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "YAP"
            good.write_text("#!/usr/bin/env bash\necho usage\nexit 0\n", encoding="utf-8")
            good.chmod(0o755)
            ok, error = Settings.validate_yap_executable(good)
            self.assertTrue(ok, error)

            bad = Path(tmp) / "bad-yap"
            bad.write_text("#!/usr/bin/env bash\necho broken >&2\nexit 3\n", encoding="utf-8")
            bad.chmod(0o755)
            ok, error = Settings.validate_yap_executable(bad)
            self.assertFalse(ok)
            self.assertIn("exit code 3", error)

            ok, error = Settings.validate_yap_executable(Path(tmp) / "missing")
            self.assertFalse(ok)
            self.assertIn("not found", error)

            noexec = Path(tmp) / "noexec"
            noexec.write_text("x", encoding="utf-8")
            noexec.chmod(0o644)
            ok, error = Settings.validate_yap_executable(noexec)
            self.assertFalse(ok)
            self.assertIn("not executable", error)

    def test_find_initial_yap_path_linux_validates_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "bpss"
            workspace = Path(tmp)
            base.mkdir()
            yap = workspace / "YAP" / "build" / "YAP"
            yap.parent.mkdir(parents=True)
            yap.write_text("#!/usr/bin/env bash\necho help\nexit 0\n", encoding="utf-8")
            yap.chmod(0o755)
            with mock.patch.object(Settings.Platform, "is_windows", return_value=False), mock.patch.dict(
                os.environ, {"BPSS_YAP_PATH": ""}, clear=False
            ), mock.patch.object(Settings.shutil, "which", return_value=None):
                self.assertEqual(Settings.find_initial_yap_path(base, workspace), yap.resolve())

    def test_normalize_settings_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"HOME": tmp}, clear=False):
                normalized = Settings.normalize_settings_path("~/games/../game/")
            self.assertEqual(normalized, os.path.normpath(os.path.join(tmp, "game")))

    def test_format_dependency_summary_reports_failures_and_fixes(self):
        payload = {
            "ok": False,
            "results": [
                {"name": "Wine", "status": "FAIL", "detail": "not found", "required": True, "hint": "apt install wine"},
                {"name": "winetricks", "status": "WARN", "detail": "optional missing", "required": False, "hint": "optional"},
                {"name": "ffmpeg", "status": "PASS", "detail": "ok", "required": True, "hint": None},
            ],
        }
        text = Settings.format_dependency_summary(payload)
        self.assertIn("Required dependencies are missing", text)
        self.assertIn("[FAIL] Wine: not found", text)
        self.assertIn("Fix: apt install wine", text)
        self.assertNotIn("winetricks", text)
        ok_text = Settings.format_dependency_summary({"ok": True, "results": [{"name": "uv", "status": "PASS", "required": True}]})
        self.assertEqual(ok_text, "All required dependencies passed.")
        warn_text = Settings.format_dependency_summary(
            {
                "ok": True,
                "results": [
                    {
                        "name": "sx.exe",
                        "status": "WARN",
                        "detail": "32-bit support missing",
                        "required": True,
                        "hint": "install wine32",
                    }
                ],
            }
        )
        self.assertIn("[WARN] sx.exe: 32-bit support missing", warn_text)
        self.assertIn("Fix: install wine32", warn_text)

    def test_run_dependency_check_parses_json_and_handles_missing_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "check_deps.py"
            script.write_text("# checker\n", encoding="utf-8")
            completed = mock.Mock(
                returncode=1,
                stdout=json.dumps({"ok": False, "results": [{"name": "Wine", "status": "FAIL"}]}),
                stderr="",
            )
            with mock.patch.object(Settings.subprocess, "run", return_value=completed) as run:
                result = Settings.run_dependency_check(script_path=script, timeout=5)
            self.assertFalse(result["ok"])
            self.assertEqual(result["returncode"], 1)
            self.assertEqual(result["results"][0]["name"], "Wine")
            self.assertEqual(run.call_args.args[0][0], sys.executable)
            self.assertEqual(run.call_args.args[0][1:], [str(script), "--json"])

            missing = Settings.run_dependency_check(script_path=Path(tmp) / "missing.py")
            self.assertFalse(missing["ok"])
            self.assertIn("not found", missing["error"])

            with mock.patch.object(Settings.subprocess, "run", return_value=mock.Mock(returncode=2, stdout="not json", stderr="err")):
                invalid = Settings.run_dependency_check(script_path=script)
            self.assertFalse(invalid["ok"])
            self.assertIn("invalid json", invalid["error"].lower())

    def test_clear_sx_cache_shows_xdg_path_and_removes_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "cache"
            cache_dir = cache_root / "sx_cache"
            cache_dir.mkdir(parents=True)
            (cache_dir / "cached.snr").write_bytes(b"data")
            with mock.patch.dict(os.environ, {"BPSS_CACHE_DIR": str(cache_root)}, clear=False), mock.patch.object(
                Settings.Platform, "is_windows", return_value=False
            ), mock.patch.object(Settings.QMessageBox, "question", return_value=Settings.QMessageBox.Yes) as question, mock.patch.object(
                Settings.QMessageBox, "information"
            ) as information:
                Settings.SettingsDialog.clear_sx_cache(object())
            self.assertIn(str(cache_dir), question.call_args.args[2])
            self.assertFalse(cache_dir.exists())
            self.assertIn(str(cache_dir), information.call_args.args[2])

    def test_stale_deleted_qthread_wrapper_is_not_running(self):
        class RunningThread:
            def isRunning(self):
                return True

        class DeletedThread:
            def isRunning(self):
                raise RuntimeError("wrapped C/C++ object of type QThread has been deleted")

        self.assertFalse(Settings._is_thread_running(None))
        self.assertFalse(Settings._is_thread_running(DeletedThread()))
        self.assertTrue(Settings._is_thread_running(RunningThread()))


if __name__ == "__main__":
    unittest.main()
