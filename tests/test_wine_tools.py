import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BPSS_DIR = Path(__file__).resolve().parent.parent
if str(BPSS_DIR) not in sys.path:
    sys.path.insert(0, str(BPSS_DIR))

import WineTools


def make_pe(machine: int) -> bytes:
    data = bytearray(0x100)
    data[0:2] = b"MZ"
    data[0x3C:0x40] = (0x80).to_bytes(4, "little")
    data[0x80:0x84] = b"PE\x00\x00"
    data[0x84:0x86] = machine.to_bytes(2, "little")
    return bytes(data)


class WineToolsTests(unittest.TestCase):
    def test_parse_pe_arch(self):
        self.assertEqual(WineTools.parse_pe_arch_bytes(make_pe(0x8664)), "x64")
        self.assertEqual(WineTools.parse_pe_arch_bytes(make_pe(0x014C)), "x86")
        self.assertIsNone(WineTools.parse_pe_arch_bytes(b"nope"))

    def test_inspect_sx_architecture_reports_32_bit(self):
        with tempfile.TemporaryDirectory() as tmp:
            sx = Path(tmp) / "sx.exe"
            sx.write_bytes(make_pe(0x014C))
            info = WineTools.inspect_sx_architecture(sx)
            self.assertTrue(info["exists"])
            self.assertEqual(info["arch"], "x86")
            self.assertTrue(info["is_32bit"])
        missing = WineTools.inspect_sx_architecture("/nonexistent/sx.exe")
        self.assertFalse(missing["exists"])
        self.assertIsNone(missing["arch"])

    def test_find_wine_prefers_wine_and_reads_version(self):
        completed = mock.Mock(returncode=0, stdout="wine-10.0\n", stderr="")
        with mock.patch.object(WineTools.shutil, "which", side_effect=lambda name: "/usr/bin/wine" if name == "wine" else None), mock.patch.object(
            WineTools.subprocess, "run", return_value=completed
        ) as run:
            info = WineTools.find_wine()
        self.assertTrue(info["ok"])
        self.assertEqual(info["path"], "/usr/bin/wine")
        self.assertEqual(info["version"], "wine-10.0")
        self.assertEqual(run.call_args.args[0], ["/usr/bin/wine", "--version"])

    def test_find_wine_reports_missing_and_failed_version(self):
        with mock.patch.object(WineTools.shutil, "which", return_value=None):
            info = WineTools.find_wine()
        self.assertFalse(info["ok"])
        self.assertIsNone(info["path"])

        with mock.patch.object(WineTools.shutil, "which", side_effect=lambda name: "/usr/bin/wine64" if name == "wine64" else None), mock.patch.object(
            WineTools.subprocess, "run", return_value=mock.Mock(returncode=1, stdout="", stderr="boom\n")
        ):
            info = WineTools.find_wine()
        self.assertFalse(info["ok"])
        self.assertIn("boom", info["error"])

    def test_find_wine_tools_reports_missing_tools(self):
        def fake_which(name):
            return f"/usr/bin/{name}" if name in ("wineboot", "winepath") else None

        with mock.patch.object(WineTools.shutil, "which", side_effect=fake_which):
            info = WineTools.find_wine_tools()
        self.assertFalse(info["ok"])
        self.assertEqual(info["missing"], ["wineserver"])

    def test_inspect_wine_environment_bundles_results(self):
        with mock.patch.object(WineTools, "find_wine", return_value={"ok": False, "path": None, "version": None, "error": "missing"}), mock.patch.object(
            WineTools, "find_wine_tools", return_value={"ok": True, "tools": {}, "missing": []}
        ):
            result = WineTools.inspect_wine_environment("/no/sx.exe")
        self.assertFalse(result["ok"])
        self.assertIn("wine", result["missing"])
        self.assertFalse(result["sx"]["exists"])


if __name__ == "__main__":
    unittest.main()
