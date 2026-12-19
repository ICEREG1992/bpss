import sys
import unittest
from pathlib import Path
from unittest import mock

BPSS_DIR = Path(__file__).resolve().parent.parent
if str(BPSS_DIR) not in sys.path:
    sys.path.insert(0, str(BPSS_DIR))

import Processing


class ProcessingSubprocessTests(unittest.TestCase):
    def test_run_external_uses_platform_hidden_kwargs(self):
        completed = mock.Mock(returncode=0)
        with mock.patch.object(Processing.subprocess, "run", return_value=completed) as run, mock.patch.object(
            Processing.Platform, "hidden_process_kwargs", return_value={"creationflags": 0x08000000}
        ):
            result = Processing.run_external(["tool", "arg"], "Test action")
        self.assertIs(result, completed)
        run.assert_called_once_with(["tool", "arg"], creationflags=0x08000000)

    def test_run_external_raises_on_nonzero_exit(self):
        completed = mock.Mock(returncode=3)
        with mock.patch.object(Processing.subprocess, "run", return_value=completed):
            with self.assertRaisesRegex(RuntimeError, "Test action failed with exit code 3"):
                Processing.run_external(["tool"], "Test action")

    def test_run_ffmpeg_does_not_access_windows_only_flag(self):
        completed = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(Processing.subprocess, "run", return_value=completed) as run, mock.patch.object(
            Processing.Platform, "hidden_process_kwargs", return_value={}
        ):
            result = Processing.run_ffmpeg(["-version"])
        self.assertIs(result, completed)
        kwargs = run.call_args.kwargs
        self.assertNotIn("creationflags", kwargs)
        self.assertTrue(kwargs["capture_output"])


if __name__ == "__main__":
    unittest.main()
