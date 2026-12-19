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


if __name__ == "__main__":
    unittest.main()
