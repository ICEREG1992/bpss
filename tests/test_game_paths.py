import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BPSS_DIR = Path(__file__).resolve().parent.parent
if str(BPSS_DIR) not in sys.path:
    sys.path.insert(0, str(BPSS_DIR))

import Helpers


class CaseInsensitivePathTests(unittest.TestCase):
    def test_exact_path_is_returned(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "SOUND" / "STREAMS"
            target.mkdir(parents=True)
            with mock.patch.object(Helpers.Platform, "is_windows", return_value=False):
                self.assertEqual(Helpers.resolve_case_insensitive(target), target)

    def test_unique_casefold_match_is_resolved(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "SOUND" / "Streams" / "StreamHeaders.Bundle"
            target.parent.mkdir(parents=True)
            target.write_text("x", encoding="utf-8")
            with mock.patch.object(Helpers.Platform, "is_windows", return_value=False):
                resolved = Helpers.resolve_case_insensitive(base / "sound" / "STREAMS" / "streamheaders.bundle")
            self.assertEqual(resolved, target)

    def test_missing_path_raises_and_allow_missing_leaf_resolves_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "Sound" / "Streams").mkdir(parents=True)
            with mock.patch.object(Helpers.Platform, "is_windows", return_value=False):
                with self.assertRaises(FileNotFoundError):
                    Helpers.resolve_case_insensitive(base / "sound" / "streams" / "missing.bin")
                resolved = Helpers.resolve_case_insensitive(
                    base / "sound" / "streams" / "Missing.Bin", allow_missing_leaf=True
                )
            self.assertEqual(resolved, base / "Sound" / "Streams" / "Missing.Bin")

    def test_ambiguous_case_variants_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "Foo").mkdir()
            try:
                (base / "foo").mkdir()
            except FileExistsError:
                self.skipTest("filesystem is case-insensitive")
            with mock.patch.object(Helpers.Platform, "is_windows", return_value=False):
                with self.assertRaises(Helpers.AmbiguousPathError):
                    Helpers.resolve_case_insensitive(base / "FOO")

    def test_windows_bypasses_resolution(self):
        path = Path("C:/Windows/does-not-exist")
        with mock.patch.object(Helpers.Platform, "is_windows", return_value=True):
            self.assertEqual(Helpers.resolve_case_insensitive(path), path)

    def test_resolve_soundtrack_source_joins_relative_zip_path_to_data_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            with mock.patch.dict(os.environ, {"BPSS_DATA_DIR": str(data)}, clear=False), mock.patch.object(
                Helpers.Platform, "is_windows", return_value=False
            ):
                resolved = Helpers.resolve_soundtrack_source("soundtracks\\MyMix\\song.wav")
            self.assertEqual(resolved, data / "soundtracks" / "MyMix" / "song.wav")

    def test_resolve_soundtrack_source_keeps_posix_absolute_but_rejects_windows_absolute(self):
        with mock.patch.object(Helpers.Platform, "is_windows", return_value=False):
            self.assertEqual(Helpers.resolve_soundtrack_source("/music/song.wav"), Path("/music/song.wav"))
            with self.assertRaisesRegex(ValueError, "Windows absolute-path"):
                Helpers.resolve_soundtrack_source(r"C:\Music\song.wav")

    def test_normalize_zip_member_rejects_traversal_and_absolute_paths(self):
        self.assertEqual(Helpers.normalize_zip_member("./soundtracks/demo/song.wav"), "soundtracks/demo/song.wav")
        self.assertEqual(Helpers.normalize_zip_member("soundtracks\\demo\\song.wav"), "soundtracks/demo/song.wav")
        for unsafe in ("../evil.txt", "/etc/passwd", r"C:\evil.txt", r"\\\\server\share\evil.txt"):
            with self.assertRaises(ValueError):
                Helpers.normalize_zip_member(unsafe)


if __name__ == "__main__":
    unittest.main()
