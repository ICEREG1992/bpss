import subprocess
import unittest
from pathlib import Path


SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"


class ScriptTests(unittest.TestCase):
    def test_shell_scripts_are_valid_bash(self):
        for script in ("check-linux.sh", "setup-linux.sh"):
            proc = subprocess.run(
                ["bash", "-n", str(SCRIPTS_DIR / script)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, f"{script}: {proc.stderr}")

    def test_setup_help(self):
        proc = subprocess.run(
            ["bash", str(SCRIPTS_DIR / "setup-linux.sh"), "--help"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Usage: setup-linux.sh", proc.stdout)


if __name__ == "__main__":
    unittest.main()
