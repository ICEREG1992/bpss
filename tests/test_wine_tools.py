import os
import subprocess
import sys
import tempfile
import time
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

    def test_build_wine_env_sets_create_only_winearch(self):
        with mock.patch.dict(os.environ, {"WINEARCH": "win32", "WINEDEBUG": "fixme"}, clear=False):
            create_env = WineTools.build_wine_env("/tmp/p", create=True)
            reuse_env = WineTools.build_wine_env("/tmp/p", create=False)
        self.assertEqual(create_env["WINEPREFIX"], "/tmp/p")
        self.assertEqual(create_env["WINEDEBUG"], "-all")
        self.assertEqual(create_env["WINEDLLOVERRIDES"], "mscoree,mshtml=")
        self.assertEqual(create_env["WINEARCH"], "win64")
        self.assertNotIn("WINEARCH", reuse_env)

    def test_ensure_wine_prefix_reuses_initialized_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp) / "prefix"
            (prefix / "drive_c").mkdir(parents=True)
            (prefix / "system.reg").write_text("reg", encoding="utf-8")
            with mock.patch.object(WineTools, "_run_wineboot_command") as run:
                self.assertEqual(WineTools.ensure_wine_prefix(prefix), prefix)
                run.assert_not_called()

    def test_ensure_wine_prefix_initializes_missing_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp) / "prefix"
            calls = []

            def fake_wineboot(wineboot, env, timeout=120):
                calls.append((wineboot, env, timeout))
                (prefix / "drive_c").mkdir(parents=True)
                (prefix / "system.reg").write_text("reg", encoding="utf-8")
                return "", ""

            with mock.patch.object(WineTools, "_find_wineboot", return_value="/usr/bin/wineboot"), mock.patch.object(
                WineTools, "_run_wineboot_command", side_effect=fake_wineboot
            ):
                result = WineTools.ensure_wine_prefix(prefix, timeout=30)
            self.assertEqual(result, prefix)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "/usr/bin/wineboot")
            self.assertEqual(calls[0][1]["WINEPREFIX"], str(prefix))
            self.assertEqual(calls[0][1]["WINEARCH"], "win64")
            self.assertEqual(calls[0][2], 30)

    def test_ensure_wine_prefix_rejects_uninitialized_nonempty_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp) / "prefix"
            prefix.mkdir()
            (prefix / "junk").write_text("x", encoding="utf-8")
            with mock.patch.object(WineTools, "_run_wineboot_command") as run:
                with self.assertRaisesRegex(RuntimeError, "exists but is not initialized"):
                    WineTools.ensure_wine_prefix(prefix)
                run.assert_not_called()

    def test_ensure_wine_prefix_serializes_concurrent_initialization(self):
        import concurrent.futures

        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp) / "prefix"
            calls = []

            def fake_wineboot(wineboot, env, timeout=120):
                calls.append(1)
                time.sleep(0.05)
                (prefix / "drive_c").mkdir(parents=True)
                (prefix / "system.reg").write_text("reg", encoding="utf-8")
                return "", ""

            with mock.patch.object(WineTools, "_find_wineboot", return_value="/usr/bin/wineboot"), mock.patch.object(
                WineTools, "_run_wineboot_command", side_effect=fake_wineboot
            ):
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                    results = list(pool.map(lambda _: WineTools.ensure_wine_prefix(prefix), range(4)))
            self.assertTrue(all(result == prefix for result in results))
            self.assertEqual(len(calls), 1)

    def test_run_wineboot_timeout_kills_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "hang.sh"
            script.write_text("#!/usr/bin/env bash\nsleep 30\n", encoding="utf-8")
            script.chmod(0o755)
            start = time.monotonic()
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                WineTools._run_wineboot_command(str(script), {}, timeout=0.2)
            self.assertLess(time.monotonic() - start, 5)

    def test_looks_like_pe_only_for_pe_binaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            pe = Path(tmp) / "sx.exe"
            pe.write_bytes(make_pe(0x014C))
            self.assertTrue(WineTools.looks_like_pe(pe))
            script = Path(tmp) / "script.sh"
            script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            self.assertFalse(WineTools.looks_like_pe(script))
            self.assertFalse(WineTools.looks_like_pe(Path(tmp) / "missing"))

    def test_translate_path_windows_uses_winepath(self):
        completed = mock.Mock(returncode=0, stdout="Z:\\home\\jules\\song.wav\n", stderr="")
        with mock.patch.object(WineTools.subprocess, "run", return_value=completed) as run:
            result = WineTools.translate_path_windows(
                "/home/jules/song.wav", env={"WINEPREFIX": "/tmp/p"}, winepath="/usr/bin/winepath"
            )
        self.assertEqual(result, r"Z:\home\jules\song.wav")
        self.assertEqual(run.call_args.args[0], ["/usr/bin/winepath", "-w", "/home/jules/song.wav"])
        self.assertEqual(run.call_args.kwargs["env"], {"WINEPREFIX": "/tmp/p"})

        with mock.patch.object(WineTools.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "winepath was not found"):
                WineTools.translate_path_windows("/home/jules/song.wav")

        with mock.patch.object(
            WineTools.subprocess, "run", return_value=mock.Mock(returncode=1, stdout="", stderr="wine error")
        ):
            with self.assertRaisesRegex(RuntimeError, "winepath failed"):
                WineTools.translate_path_windows("/x", winepath="/usr/bin/winepath")

    def test_prepare_sx_invocation_without_staging(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = base / "song.wav"
            source.write_bytes(b"audio")
            output = base / "out"
            with mock.patch.object(WineTools, "ensure_wine_prefix", return_value=base / "prefix"), mock.patch.object(
                WineTools, "find_wine", return_value={"ok": True, "path": "/usr/bin/wine", "version": "wine-10", "error": None}
            ), mock.patch.object(WineTools.shutil, "which", return_value="/usr/bin/winepath"), mock.patch.object(
                WineTools,
                "translate_path_windows",
                side_effect=lambda path, env=None, winepath=None: f"Z:\\safe\\{Path(path).name}",
            ):
                prep = WineTools.prepare_sx_invocation(source, output)
        self.assertFalse(prep["staged_input"])
        self.assertFalse(prep["staged_output"])
        self.assertEqual(prep["input_path"], str(source))
        self.assertEqual(prep["input_windows"], r"Z:\safe\song.wav")
        self.assertEqual(prep["output_base"], str(output))
        self.assertEqual(prep["output_windows"], r"Z:\safe\out")
        self.assertEqual(prep["cleanup"], [])
        self.assertEqual(prep["wine"], "/usr/bin/wine")

    def test_prepare_sx_invocation_stages_unsafe_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = base / "söng file.wav"
            source.write_bytes(b"audio-bytes")
            output = base / "out"
            staging_cache = base / "cache"

            def fake_translate(path, env=None, winepath=None):
                text = str(path)
                if text == str(source):
                    return "Z:\\unsafe\\söng file.wav"
                if "sx_stage" in text or "bpss-sx-stage" in text:
                    if "in_" in Path(text).name:
                        return r"Z:\safe\in_staged.wav"
                    return r"Z:\safe\out_staged"
                return "Z:\\" + "x" * 300

            with mock.patch.dict(os.environ, {"BPSS_CACHE_DIR": str(staging_cache)}, clear=False), mock.patch.object(
                WineTools, "ensure_wine_prefix", return_value=base / "prefix"
            ), mock.patch.object(
                WineTools, "find_wine", return_value={"ok": True, "path": "/usr/bin/wine", "version": "wine-10", "error": None}
            ), mock.patch.object(WineTools.shutil, "which", return_value="/usr/bin/winepath"), mock.patch.object(
                WineTools, "translate_path_windows", side_effect=fake_translate
            ):
                prep = WineTools.prepare_sx_invocation(source, output)
                self.assertTrue(prep["staged_input"])
                self.assertTrue(prep["staged_output"])
                staged_input = Path(prep["cleanup"][0])
                self.assertTrue(staged_input.is_file())
                self.assertEqual(staged_input.read_bytes(), b"audio-bytes")
                self.assertEqual(prep["input_windows"], r"Z:\safe\in_staged.wav")
                self.assertEqual(prep["output_windows"], r"Z:\safe\out_staged")
                self.assertNotEqual(prep["output_base"], str(output))
                staged_input.unlink()

    def test_classify_sx_failure_categories(self):
        with mock.patch.object(WineTools.shutil, "which", return_value=None):
            diag = WineTools.classify_sx_failure(
                53, "", "err:module:import_dll Library msvcp140.dll not found", prefix="/tmp/prefix"
            )
        self.assertEqual(diag["category"], "missing_dll")
        self.assertIn("vcrun2015", diag["hint"])
        self.assertIn("/tmp/prefix", diag["hint"])

        with tempfile.TemporaryDirectory() as tmp:
            sx = Path(tmp) / "sx.exe"
            sx.write_bytes(make_pe(0x014C))
            diag = WineTools.classify_sx_failure(
                193, "", "wine: Bad EXE format for Z:\\sx.exe", sx_path=sx, prefix="/tmp/prefix"
            )
        self.assertEqual(diag["category"], "missing_32bit")
        self.assertIn("wine32", diag["hint"])

        diag = WineTools.classify_sx_failure(1, "", "wine: failed to initialize", prefix="/tmp/prefix")
        self.assertEqual(diag["category"], "prefix")
        self.assertIn("prefix", diag["hint"].lower())

        diag = WineTools.classify_sx_failure(1, "", "cannot open display", prefix="/tmp/prefix")
        self.assertEqual(diag["category"], "display")

        diag = WineTools.classify_sx_failure(-1, "", "", prefix="/tmp/prefix", timed_out=True)
        self.assertEqual(diag["category"], "timeout")

        diag = WineTools.classify_sx_failure(2, "", "something bad happened", prefix="/tmp/prefix")
        self.assertEqual(diag["category"], "sx_error")
        self.assertIn("something bad happened", diag["tail"])

    def test_raise_sx_failure_logs_and_mentions_log_path(self):
        with mock.patch.object(WineTools.Platform, "append_log", return_value=Path("/tmp/wine_sx.log")) as log:
            with self.assertRaisesRegex(RuntimeError, "Full log: /tmp/wine_sx.log"):
                WineTools.raise_sx_failure(
                    ["/usr/bin/wine", "sx.exe"],
                    2,
                    "",
                    "generic error",
                    prefix="/tmp/prefix",
                )
        self.assertIn("generic error", log.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
