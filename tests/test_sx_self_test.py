import os
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

BPSS_DIR = Path(__file__).resolve().parent.parent
if str(BPSS_DIR) not in sys.path:
    sys.path.insert(0, str(BPSS_DIR))

import SxSelfTest


class SxSelfTestTests(unittest.TestCase):
    def test_create_test_wav_is_valid_wave(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = SxSelfTest.create_test_wav(Path(tmp) / "test.wav")
            with wave.open(str(wav), "rb") as handle:
                self.assertEqual(handle.getnchannels(), 1)
                self.assertEqual(handle.getsampwidth(), 2)
                self.assertGreater(handle.getnframes(), 0)
                self.assertGreater(len(handle.readframes(handle.getnframes())), 0)

    def test_self_test_success_with_stub_sx(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_sx = base / "fake_sx.sh"
            fake_sx.write_text(
                "#!/usr/bin/env bash\n"
                "out=''\n"
                "for arg in \"$@\"; do out=\"$arg\"; done\n"
                "out=\"${out#-=}\"\n"
                "printf 'snr' > \"${out}.SNR\"\n"
                "printf 'sns' > \"${out}.SNS\"\n"
                "exit 0\n",
                encoding="utf-8",
            )
            fake_sx.chmod(0o755)
            env = {"BPSS_CACHE_DIR": str(base / "cache")}
            with mock.patch.dict(os.environ, env, clear=False):
                result = SxSelfTest.run_sx_self_test({"audio": str(fake_sx)}, timeout=10)
            self.assertTrue(result["ok"], result["message"])
            self.assertFalse(result["wine_used"])
            self.assertIn("succeeded", result["message"])
            self.assertIsNotNone(result["log_path"])
            self.assertTrue(Path(result["log_path"]).is_file())
            self.assertIn("success", Path(result["log_path"]).read_text(encoding="utf-8"))

    def test_self_test_failure_reports_log_and_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_sx = base / "fail_sx.sh"
            fake_sx.write_text("#!/usr/bin/env bash\necho bad >&2\nexit 4\n", encoding="utf-8")
            fake_sx.chmod(0o755)
            env = {"BPSS_CACHE_DIR": str(base / "cache")}
            with mock.patch.dict(os.environ, env, clear=False):
                result = SxSelfTest.run_sx_self_test({"audio": str(fake_sx)}, timeout=10)
            self.assertFalse(result["ok"])
            self.assertIn("exit code 4", result["message"])
            self.assertIsNotNone(result["log_path"])
            self.assertIn("bad", Path(result["log_path"]).read_text(encoding="utf-8"))

    def test_self_test_missing_sx_reports_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"BPSS_CACHE_DIR": str(Path(tmp) / "cache")}
            with mock.patch.dict(os.environ, env, clear=False):
                result = SxSelfTest.run_sx_self_test({"audio": str(Path(tmp) / "missing.exe")})
            self.assertFalse(result["ok"])
            self.assertIn("not found", result["message"])
            self.assertIsNotNone(result["log_path"])

    def test_self_test_uses_wine_for_pe_sx(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_sx = base / "sx.exe"
            fake_sx.write_bytes(b"MZ")
            env = {"BPSS_CACHE_DIR": str(base / "cache")}
            work_dir = base / "cache" / "work"
            staged_out = base / "stage" / "out_abc"
            staged_base = staged_out.parent
            staged_base.mkdir(parents=True)

            def fake_run(command, is_cancelled=None, poll_interval=0.05, env=None, timeout=None):
                self.assertEqual(command[0], "/usr/bin/wine")
                self.assertEqual(command[1], str(fake_sx))
                self.assertEqual(timeout, 10)
                (staged_base / "out_abc.SNR").write_bytes(b"snr")
                (staged_base / "out_abc.SNS").write_bytes(b"sns")
                return subprocess.CompletedProcess(command, 0, "", "")

            prep = {
                "prefix": str(base / "prefix"),
                "wine": "/usr/bin/wine",
                "env": {"WINEPREFIX": str(base / "prefix")},
                "input_path": str(work_dir / "selftest_input.wav"),
                "input_windows": r"Z:\safe\in.wav",
                "output_base": str(staged_out),
                "output_windows": r"Z:\safe\out_abc",
                "staged_output": True,
                "cleanup": [],
            }
            with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
                SxSelfTest.WineTools, "looks_like_pe", return_value=True
            ), mock.patch.object(
                SxSelfTest.WineTools, "prepare_sx_invocation", return_value=prep
            ), mock.patch.object(
                SxSelfTest.Processing, "_run_cancellable", side_effect=fake_run
            ):
                result = SxSelfTest.run_sx_self_test({"audio": str(fake_sx)}, timeout=10)
            self.assertTrue(result["ok"], result["message"])
            self.assertTrue(result["wine_used"])
            self.assertEqual(list(staged_base.glob("out_abc.*")), [])


if __name__ == "__main__":
    unittest.main()
