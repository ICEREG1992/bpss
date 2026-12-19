import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BPSS_DIR = Path(__file__).resolve().parent.parent
if str(BPSS_DIR) not in sys.path:
    sys.path.insert(0, str(BPSS_DIR))

import Processing


class ProcessingSubprocessTests(unittest.TestCase):
    def setUp(self):
        Processing._FFMPEG_VALIDATED.clear()

    def test_run_external_uses_platform_hidden_kwargs(self):
        completed = mock.Mock(returncode=0, stdout="ok", stderr="")
        with mock.patch.object(Processing.subprocess, "run", return_value=completed) as run, mock.patch.object(
            Processing.Platform, "hidden_process_kwargs", return_value={"creationflags": 0x08000000}
        ):
            result = Processing.run_external(["tool", "arg"], "Test action")
        self.assertIs(result, completed)
        kwargs = run.call_args.kwargs
        self.assertEqual(kwargs["creationflags"], 0x08000000)
        self.assertTrue(kwargs["capture_output"])
        self.assertEqual(run.call_args.args[0], ["tool", "arg"])

    def test_run_external_raises_on_nonzero_exit_with_tail(self):
        completed = mock.Mock(returncode=3, stdout="some stdout", stderr="boom details")
        with mock.patch.object(Processing.subprocess, "run", return_value=completed), mock.patch.object(
            Processing.Platform, "append_log"
        ):
            with self.assertRaisesRegex(RuntimeError, "Test action failed with exit code 3") as ctx:
                Processing.run_external(["tool"], "Test action")
        self.assertIn("boom details", str(ctx.exception))

    def test_run_ffmpeg_does_not_access_windows_only_flag(self):
        completed = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(Processing.subprocess, "run", return_value=completed) as run, mock.patch.object(
            Processing.Platform, "hidden_process_kwargs", return_value={}
        ), mock.patch.object(Processing, "resolve_ffmpeg", return_value="/usr/bin/ffmpeg"):
            result = Processing.run_ffmpeg(["-version"])
        self.assertIs(result, completed)
        kwargs = run.call_args.kwargs
        self.assertNotIn("creationflags", kwargs)
        self.assertTrue(kwargs["capture_output"])
        self.assertEqual(run.call_args.args[0], ["/usr/bin/ffmpeg", "-hide_banner", "-nostdin", "-version"])

    def test_resolve_ffmpeg_honors_override_and_reports_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            ffmpeg = Path(tmp) / "ffmpeg"
            ffmpeg.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            ffmpeg.chmod(0o755)
            with mock.patch.dict(os.environ, {"BPSS_FFMPEG_PATH": str(ffmpeg)}, clear=False):
                self.assertEqual(Processing.resolve_ffmpeg(), str(ffmpeg))
        with mock.patch.dict(os.environ, {"BPSS_FFMPEG_PATH": ""}, clear=False), mock.patch.object(
            Processing.Platform, "is_windows", return_value=False
        ), mock.patch.object(Processing.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "ffmpeg executable not found"):
                Processing.resolve_ffmpeg()

    def test_validate_ffmpeg_checks_required_filters(self):
        version = mock.Mock(returncode=0, stdout="ffmpeg version test", stderr="")
        filters = mock.Mock(returncode=0, stdout=" T. alimiter A->A\n .. loudnorm A->A\n", stderr="")
        with mock.patch.object(Processing, "resolve_ffmpeg", return_value="/usr/bin/ffmpeg"), mock.patch.object(
            Processing.subprocess, "run", side_effect=[version, filters]
        ):
            with self.assertRaisesRegex(RuntimeError, "asoftclip"):
                Processing.validate_ffmpeg()

    def test_validate_ffmpeg_success_caches_path(self):
        version = mock.Mock(returncode=0, stdout="ffmpeg version test", stderr="")
        filters = mock.Mock(
            returncode=0,
            stdout=" T. alimiter A->A\n TS asoftclip A->A\n .. loudnorm A->A\n",
            stderr="",
        )
        with mock.patch.object(Processing, "resolve_ffmpeg", return_value="/usr/bin/ffmpeg"), mock.patch.object(
            Processing.subprocess, "run", side_effect=[version, filters]
        ) as run:
            self.assertEqual(Processing.validate_ffmpeg(), "/usr/bin/ffmpeg")
            self.assertEqual(Processing.validate_ffmpeg(), "/usr/bin/ffmpeg")
        self.assertEqual(run.call_count, 2)


if __name__ == "__main__":
    unittest.main()
