import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BPSS_DIR = Path(__file__).resolve().parent.parent
if str(BPSS_DIR) not in sys.path:
    sys.path.insert(0, str(BPSS_DIR))

import Processing


class IntegrationSmokeTests(unittest.TestCase):
    def test_bpss_starts_offscreen_without_writing_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cwd = base / "cwd"
            cwd.mkdir()
            config = base / "config"
            data = base / "data"
            cache = base / "cache"
            game = base / "game"
            game.mkdir()
            config.mkdir()
            data.mkdir()
            audio = base / "sx.exe"
            audio.write_bytes(b"MZ")
            yap = base / "YAP"
            yap.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            yap.chmod(0o755)
            settings = {
                "game": str(game),
                "audio": str(audio),
                "yap": str(yap),
                "actions": False,
                "warn": True,
                "mod": False,
                "match": True,
                "normalize": True,
            }
            (config / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
            key = hashlib.sha256(os.path.normpath(os.path.abspath(str(game))).encode()).hexdigest()[:8]
            (data / f"{key}.json").write_text("{}", encoding="utf-8")

            env = os.environ.copy()
            env.update(
                {
                    "QT_QPA_PLATFORM": "offscreen",
                    "BPSS_CONFIG_DIR": str(config),
                    "BPSS_DATA_DIR": str(data),
                    "BPSS_CACHE_DIR": str(cache),
                    "BPSS_WINEPREFIX": str(base / "wineprefix"),
                }
            )
            code = (
                "import sys\n"
                f"sys.path.insert(0, {str(BPSS_DIR)!r})\n"
                "from PyQt5.QtWidgets import QApplication\n"
                "import BPSS\n"
                "app = QApplication([])\n"
                "window = BPSS.SoundtrackViewer()\n"
                "window.show()\n"
                "app.processEvents()\n"
                "print('startup-ok')\n"
                "window.close()\n"
                "app.quit()\n"
            )
            proc = subprocess.run(
                [sys.executable, "-c", code],
                cwd=str(cwd),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            self.assertIn("startup-ok", proc.stdout)
            self.assertEqual(list(cwd.iterdir()), [])

    def test_checker_reports_missing_required_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cwd = base / "cwd"
            cwd.mkdir()
            empty_bin = base / "empty-bin"
            empty_bin.mkdir()
            env = os.environ.copy()
            env.update(
                {
                    "PATH": str(empty_bin),
                    "BPSS_SX_PATH": str(base / "missing-sx.exe"),
                    "BPSS_YAP_PATH": str(base / "missing-YAP"),
                    "BPSS_FFMPEG_PATH": str(base / "missing-ffmpeg"),
                    "XDG_CONFIG_HOME": str(base / "config"),
                    "XDG_DATA_HOME": str(base / "data"),
                    "XDG_CACHE_HOME": str(base / "cache"),
                    "BPSS_WINEPREFIX": str(base / "prefix"),
                }
            )
            isolated_scripts = base / "isolated" / "bpss" / "scripts"
            isolated_scripts.mkdir(parents=True)
            checker = isolated_scripts / "check_deps.py"
            shutil.copy2(BPSS_DIR / "scripts" / "check_deps.py", checker)
            proc = subprocess.run(
                [sys.executable, str(checker), "--json"],
                cwd=str(cwd),
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertNotEqual(proc.returncode, 0)
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["ok"])
            by_name = {result["name"]: result for result in payload["results"]}
            self.assertEqual(by_name["ffmpeg"]["status"], "FAIL")
            self.assertEqual(by_name["sx.exe"]["status"], "FAIL")
            self.assertEqual(by_name["YAP"]["status"], "FAIL")
            self.assertEqual(list(cwd.iterdir()), [])

    def test_reset_files_restores_mixed_case_backups(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp) / "Game"
            sound = game / "sound"
            streams = sound / "streams"
            streams.mkdir(parents=True)
            (sound / "burnoutglobaldata.bin").write_bytes(b"current")
            (sound / "burnoutglobaldata.bin.old").write_bytes(b"original")
            (streams / "streamheaders.bundle").write_bytes(b"current-headers")
            (streams / "streamheaders.bundle.old").write_bytes(b"original-headers")
            (streams / "test.sns").write_bytes(b"current-sns")
            (streams / "test.sns.old").write_bytes(b"original-sns")

            Processing.reset_files({"game": str(game)})

            self.assertEqual((sound / "burnoutglobaldata.bin").read_bytes(), b"original")
            self.assertFalse((sound / "burnoutglobaldata.bin.old").exists())
            self.assertEqual((streams / "streamheaders.bundle").read_bytes(), b"original-headers")
            self.assertFalse((streams / "streamheaders.bundle.old").exists())
            self.assertEqual((streams / "test.sns").read_bytes(), b"original-sns")
            self.assertFalse((streams / "test.sns.old").exists())


if __name__ == "__main__":
    unittest.main()
