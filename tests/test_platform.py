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

import Platform


class PlatformTests(unittest.TestCase):
    def test_xdg_directories_and_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            env = {
                "BPSS_CONFIG_DIR": str(base / "cfg"),
                "BPSS_DATA_DIR": str(base / "data"),
                "BPSS_CACHE_DIR": str(base / "cache"),
            }
            with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(Platform, "is_windows", return_value=False):
                self.assertEqual(Platform.config_dir(), base / "cfg")
                self.assertEqual(Platform.data_dir(), base / "data")
                self.assertEqual(Platform.cache_dir(), base / "cache")
                self.assertEqual(Platform.work_dir(), base / "cache" / "work")
                self.assertEqual(Platform.sx_cache_dir(), base / "cache" / "sx_cache")
                self.assertEqual(Platform.settings_path(), base / "cfg" / "settings.json")
                self.assertEqual(Platform.pointer_cache_path("abc123"), base / "data" / "abc123.json")
                self.assertEqual(Platform.soundtracks_dir(), base / "data" / "soundtracks")

    def test_relative_xdg_values_fall_back_to_home(self):
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": "relative", "BPSS_DATA_DIR": ""}, clear=False):
            with mock.patch.object(Platform, "is_windows", return_value=False):
                self.assertEqual(Platform.data_dir(), Path.home() / ".local/share" / "bpss")

    def test_windows_layout_is_preserved(self):
        with mock.patch.object(Platform, "is_windows", return_value=True):
            self.assertEqual(Platform.config_dir(), Path("."))
            self.assertEqual(Platform.settings_path(), Path("settings.json"))
            self.assertEqual(Platform.data_dir(), Path("."))
            self.assertEqual(Platform.pointer_cache_path("abc"), Path("abc.json"))
            self.assertEqual(Platform.cache_dir(), Path("temp"))
            self.assertEqual(Platform.work_dir(), Path("temp"))
            self.assertEqual(Platform.sx_cache_dir(), Path("temp") / "sx_cache")

    def test_atomic_write_json_replaces_file_without_temp_leftovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "nested" / "settings.json"
            Platform.atomic_write_json(target, {"a": 1}, indent=2)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"a": 1})
            Platform.atomic_write_json(target, {"b": 2}, indent=2)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"b": 2})
            leftovers = [p.name for p in target.parent.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

    def test_hidden_process_kwargs_platform_specific(self):
        with mock.patch.object(Platform, "is_windows", return_value=False):
            self.assertEqual(Platform.hidden_process_kwargs(), {})
        with mock.patch.object(Platform, "is_windows", return_value=True), mock.patch.object(
            Platform.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True
        ):
            self.assertEqual(Platform.hidden_process_kwargs(), {"creationflags": 0x08000000})

    def test_wine_prefix_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp) / "prefix"
            with mock.patch.dict(os.environ, {"BPSS_WINEPREFIX": str(prefix)}, clear=False):
                self.assertEqual(Platform.wine_prefix_dir(), prefix)


if __name__ == "__main__":
    unittest.main()
