import subprocess
import unittest
from pathlib import Path


SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"


class ScriptTests(unittest.TestCase):
    def test_shell_scripts_are_valid_bash(self):
        scripts = [SCRIPTS_DIR / name for name in ("check-linux.sh", "setup-linux.sh")]
        scripts.append(SCRIPTS_DIR.parent / "run.sh")
        for script in scripts:
            proc = subprocess.run(
                ["bash", "-n", str(script)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, f"{script.name}: {proc.stderr}")

    def test_setup_help(self):
        proc = subprocess.run(
            ["bash", str(SCRIPTS_DIR / "setup-linux.sh"), "--help"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Usage: setup-linux.sh", proc.stdout)

    def test_run_help(self):
        proc = subprocess.run(
            ["bash", str(SCRIPTS_DIR.parent / "run.sh"), "--help"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Usage: run.sh", proc.stdout)


if __name__ == "__main__":
    unittest.main()
