import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


CHECKER_PATH = Path(__file__).resolve().parent.parent / "scripts" / "check_deps.py"
SPEC = importlib.util.spec_from_file_location("check_deps", CHECKER_PATH)
check_deps = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = check_deps
SPEC.loader.exec_module(check_deps)


def make_pe(machine: int) -> bytes:
    data = bytearray(0x100)
    data[0:2] = b"MZ"
    data[0x3C:0x40] = (0x80).to_bytes(4, "little")
    data[0x80:0x84] = b"PE\x00\x00"
    data[0x84:0x86] = machine.to_bytes(2, "little")
    return bytes(data)


class CheckerTests(unittest.TestCase):
    def test_parse_pe_arch_recognizes_x64_and_x86(self):
        self.assertEqual(check_deps.parse_pe_arch(make_pe(0x8664)), "x64")
        self.assertEqual(check_deps.parse_pe_arch(make_pe(0x014C)), "x86")
        self.assertIsNone(check_deps.parse_pe_arch(b"not a pe"))
        self.assertIsNone(check_deps.parse_pe_arch(make_pe(0x1234)))

    def test_xdg_base_ignores_relative_values(self):
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": "/tmp/custom-data"}, clear=False):
            self.assertEqual(check_deps.xdg_base("XDG_DATA_HOME", ".local/share"), Path("/tmp/custom-data"))
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": "relative/path"}, clear=False):
            expected = Path.home() / ".local/share"
            self.assertEqual(check_deps.xdg_base("XDG_DATA_HOME", ".local/share"), expected)

    def test_find_first_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "missing"
            second = Path(tmp) / "present"
            second.write_text("x", encoding="utf-8")
            self.assertEqual(check_deps.find_first_existing([first, second]), second)
            self.assertIsNone(check_deps.find_first_existing([first]))

    def test_overall_ok_only_fails_on_required_failures(self):
        results = [
            check_deps.CheckResult("required", "FAIL", "bad", required=True),
            check_deps.CheckResult("optional", "WARN", "optional", required=False),
        ]
        self.assertFalse(check_deps.overall_ok(results))
        results = [
            check_deps.CheckResult("required", "PASS", "ok", required=True),
            check_deps.CheckResult("optional", "WARN", "optional", required=False),
        ]
        self.assertTrue(check_deps.overall_ok(results))

    def test_render_text_reports_failure_summary(self):
        text = check_deps.render_text(
            [
                check_deps.CheckResult("thing", "FAIL", "missing", required=True, hint="install it"),
                check_deps.CheckResult("other", "PASS", "present", required=True),
            ]
        )
        self.assertIn("[FAIL] thing", text)
        self.assertIn("fix: install it", text)
        self.assertIn("Summary: FAIL", text)

    def test_parse_filter_names_reads_ffmpeg_listing(self):
        sample = """
Filters:
 T. alimiter          A->A       Audio lookahead limiter.
 TS asoftclip         A->A       Audio Soft Clipper.
 .. loudnorm          A->A       EBU R128 loudness normalization
 ... overlay          VV->V      Overlay a video source on top of the input.
"""
        self.assertEqual(check_deps.parse_filter_names(sample), {"alimiter", "asoftclip", "loudnorm"})


if __name__ == "__main__":
    unittest.main()
