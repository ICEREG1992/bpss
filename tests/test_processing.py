import json
import os
import sys
import tempfile
import time
import unittest
import zipfile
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

    def test_cleanup_and_find_sx_outputs_are_case_insensitive(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"BPSS_CACHE_DIR": str(Path(tmp) / "cache")}, clear=False):
                work_dir = Processing.Platform.work_dir()
                work_dir.mkdir(parents=True)
                base = work_dir / "STREAM1"
                uppercase_snr = work_dir / "STREAM1.SNR"
                uppercase_sns = work_dir / "STREAM1.SNS"
                uppercase_snr.write_bytes(b"snr")
                uppercase_sns.write_bytes(b"sns")
                self.assertEqual(
                    set(Processing.find_sx_outputs(base)),
                    {uppercase_snr, uppercase_sns},
                )
                Processing.cleanup_stream_outputs(base)
                self.assertFalse(uppercase_snr.exists())
                self.assertFalse(uppercase_sns.exists())

    def test_convert_song_normalizes_mixed_case_outputs_and_caches(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_sx = base / "fake_sx.sh"
            fake_sx.write_text(
                "#!/usr/bin/env bash\n"
                "out=''\n"
                "for arg in \"$@\"; do out=\"$arg\"; done\n"
                "out=\"${out#-=}\"\n"
                "printf 'snr-data' > \"${out}.SNR\"\n"
                "printf 'sns-data' > \"${out}.SNS\"\n"
                "exit 0\n",
                encoding="utf-8",
            )
            fake_sx.chmod(0o755)
            source = base / "song.wav"
            source.write_bytes(b"not-real-audio")
            env = {"BPSS_CACHE_DIR": str(base / "cache")}
            with mock.patch.dict(os.environ, env, clear=False):
                Processing.convertSong(
                    str(source),
                    "TESTSTREAM",
                    {"audio": str(fake_sx), "match": False, "normalize": False},
                    "song",
                    None,
                )
                work_dir = Processing.Platform.work_dir()
                self.assertEqual((work_dir / "TESTSTREAM.snr").read_bytes(), b"snr-data")
                self.assertEqual((work_dir / "TESTSTREAM.sns").read_bytes(), b"sns-data")
                names = {p.name for p in work_dir.iterdir()}
                self.assertNotIn("TESTSTREAM.SNR", names)
                self.assertNotIn("TESTSTREAM.SNS", names)
                cache_files = list(Processing.Platform.sx_cache_dir().iterdir())
                self.assertEqual(len(cache_files), 2)
                self.assertFalse(any(p.name.endswith(".tmp") for p in cache_files))

                # A corrupt/unavailable sx path must not be used on a cache hit.
                Processing.convertSong(
                    str(source),
                    "TESTSTREAM",
                    {"audio": str(base / "missing-sx"), "match": False, "normalize": False},
                    "song",
                    None,
                )
                self.assertTrue((work_dir / "TESTSTREAM.snr").exists())
                self.assertTrue((work_dir / "TESTSTREAM.sns").exists())

    def test_convert_song_clears_stale_outputs_before_sx(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_sx = base / "fake_sx.sh"
            fake_sx.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            fake_sx.chmod(0o755)
            source = base / "song.wav"
            source.write_bytes(b"not-real-audio")
            env = {"BPSS_CACHE_DIR": str(base / "cache")}
            with mock.patch.dict(os.environ, env, clear=False):
                work_dir = Processing.Platform.work_dir()
                work_dir.mkdir(parents=True)
                stale_snr = work_dir / "TESTSTREAM.SNR"
                stale_sns = work_dir / "TESTSTREAM.SNS"
                stale_snr.write_bytes(b"stale")
                stale_sns.write_bytes(b"stale")
                with self.assertRaisesRegex(RuntimeError, "sx did not produce expected output"):
                    Processing.convertSong(
                        str(source),
                        "TESTSTREAM",
                        {"audio": str(fake_sx), "match": False, "normalize": False},
                        "song",
                        None,
                    )
                self.assertFalse(stale_snr.exists())
                self.assertFalse(stale_sns.exists())

    def test_export_files_resolves_relative_zip_source_against_data_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data = base / "data"
            source = data / "soundtracks" / "MyMix" / "song.wav"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"audio-bytes")
            soundtrack = base / "MyMix.soundtrack"
            soundtrack.write_text(
                json.dumps(
                    {
                        "song1": {
                            "strings": {"title": "Song"},
                            "source": r"soundtracks\MyMix\song.wav",
                        }
                    }
                ),
                encoding="utf-8",
            )
            export_path = base / "export.zip"
            with mock.patch.dict(os.environ, {"BPSS_DATA_DIR": str(data)}, clear=False):
                Processing.export_files({}, str(soundtrack), str(export_path))
            with zipfile.ZipFile(export_path) as archive:
                self.assertIn("song.wav", archive.namelist())
                self.assertEqual(archive.read("song.wav"), b"audio-bytes")

    def test_export_files_rejects_windows_absolute_source_on_linux(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            soundtrack = base / "mix.soundtrack"
            soundtrack.write_text(
                json.dumps(
                    {
                        "song1": {
                            "strings": {"title": "Song"},
                            "source": r"C:\Music\song.wav",
                        }
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.object(Processing.Platform, "is_windows", return_value=False):
                with self.assertRaisesRegex(RuntimeError, "Windows absolute-path"):
                    Processing.export_files({}, str(soundtrack), str(base / "export.zip"))

    def test_preflight_apply_validates_game_files_and_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            game = base / "game"
            sound = game / "SOUND"
            streams = sound / "STREAMS"
            streams.mkdir(parents=True)
            (sound / "BURNOUTGLOBALDATA.BIN").write_bytes(b"bin")
            (streams / "STREAMHEADERS.BUNDLE").write_bytes(b"headers")
            (streams / "TEST.SNS").write_bytes(b"sns")
            yap = base / "YAP"
            yap.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            yap.chmod(0o755)
            source = base / "song.wav"
            source.write_bytes(b"audio")
            settings = {"game": str(game), "yap": str(yap)}
            st = {
                "song1": {
                    "strings": {"title": "Song", "stream": "test"},
                    "source": str(source),
                }
            }
            info = Processing.preflight_apply(settings, st)
            self.assertEqual(info["bin_loc"], sound / "BURNOUTGLOBALDATA.BIN")
            self.assertEqual(info["headers_loc"], streams / "STREAMHEADERS.BUNDLE")
            self.assertEqual(info["sources"]["song1"], source)
            self.assertEqual(info["sns_files"]["song1"], streams / "TEST.SNS")

            st["song1"]["source"] = str(base / "missing.wav")
            with self.assertRaises(FileNotFoundError):
                Processing.preflight_apply(settings, st)

            st["song1"]["source"] = r"C:\Music\song.wav"
            with mock.patch.object(Processing.Platform, "is_windows", return_value=False):
                with self.assertRaisesRegex(RuntimeError, "Windows absolute-path"):
                    Processing.preflight_apply(settings, st)

    def test_write_pointers_preflight_runs_before_external_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            soundtrack = base / "mix.soundtrack"
            soundtrack.write_text("{}", encoding="utf-8")
            pointers = base / "pointers.json"
            pointers.write_text("{}", encoding="utf-8")
            settings = {"game": str(base / "missing-game"), "yap": ""}
            with mock.patch.object(Processing, "run_external") as run_external:
                with self.assertRaises(FileNotFoundError):
                    Processing.write_pointers(settings, str(soundtrack), str(pointers))
                run_external.assert_not_called()

    def test_raise_partial_reports_modified_files(self):
        with self.assertRaisesRegex(RuntimeError, "Already modified game files"):
            Processing._raise_partial(OSError("boom"), ["/game/SOUND/BURNOUTGLOBALDATA.BIN"])
        with self.assertRaisesRegex(OSError, "boom"):
            Processing._raise_partial(OSError("boom"), [])

    def test_pointer_cache_fingerprint_detects_game_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            game = base / "game"
            sound = game / "SOUND"
            sound.mkdir(parents=True)
            bin_path = sound / "BURNOUTGLOBALDATA.BIN"
            bin_path.write_bytes(b"version-1")
            pointers_file = base / "cache.json"
            pointers_file.write_text("{}", encoding="utf-8")
            settings = {"game": str(game)}
            self.assertTrue(Processing.write_pointer_meta(settings, pointers_file))
            self.assertTrue(Processing.pointer_cache_matches_game(settings, pointers_file))

            bin_path.write_bytes(b"version-2-longer")
            self.assertFalse(Processing.pointer_cache_matches_game(settings, pointers_file))
            Processing.write_pointer_meta(settings, pointers_file)
            self.assertTrue(Processing.pointer_cache_matches_game(settings, pointers_file))

            Processing.pointer_meta_path(pointers_file).unlink()
            self.assertFalse(Processing.pointer_cache_matches_game(settings, pointers_file))

    def test_update_pointer_cache_strings_after_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            game = base / "game"
            (game / "SOUND").mkdir(parents=True)
            (game / "SOUND" / "BURNOUTGLOBALDATA.BIN").write_bytes(b"bin")
            pointers_file = base / "cache.json"
            ptrs = {
                "song1": {
                    "strings": {"title": "Old", "stream": "Stream", "artist": "Artist", "album": "Album"},
                    "ptrs": {"title": [100]},
                    "overrides": {"title": 100},
                },
                "missing": {},
            }
            st = {
                "song1": {"strings": {"title": "New", "stream": "Stream", "artist": "Artist", "album": "Album"}},
                "missing": {"strings": {"title": "", "stream": "", "artist": "", "album": ""}},
            }
            Processing.update_pointer_cache_after_apply({"game": str(game)}, str(pointers_file), ptrs, st)
            saved = json.loads(pointers_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["song1"]["strings"]["title"], "New")
            self.assertEqual(saved["song1"]["overrides"], {"title": 100})
            self.assertEqual(saved["missing"], {})
            self.assertTrue(Processing.pointer_cache_matches_game({"game": str(game)}, str(pointers_file)))

    def test_conversion_workers_bounds_wine_and_honors_overrides(self):
        streams = [f"STREAM{i}" for i in range(10)]
        with mock.patch.object(Processing.Platform, "is_windows", return_value=False), mock.patch.object(
            Processing.WineTools, "looks_like_pe", return_value=True
        ):
            self.assertEqual(Processing.conversion_workers({"audio": "/path/sx.exe"}, streams), 2)
            self.assertEqual(Processing.conversion_workers({"audio": "/path/sx.exe", "workers": 5}, streams), 5)
            self.assertEqual(Processing.conversion_workers({"audio": "/path/sx.exe", "workers": "bad"}, streams), 2)
            self.assertEqual(Processing.conversion_workers({"audio": "/path/sx.exe"}, ["ONE"]), 1)
            self.assertEqual(
                Processing.conversion_workers({"audio": "/path/sx.exe"}, ["DUP", "DUP"]), 1
            )
        with mock.patch.object(Processing.Platform, "is_windows", return_value=False), mock.patch.object(
            Processing.WineTools, "looks_like_pe", return_value=False
        ), mock.patch.object(Processing.os, "cpu_count", return_value=8):
            self.assertEqual(Processing.conversion_workers({"audio": "/path/sx.exe"}, streams), 6)
            self.assertEqual(Processing.conversion_workers({"audio": "/path/sx.exe", "workers": 3}, streams), 3)

    @unittest.skipUnless(os.name == "posix", "process-group test is POSIX-specific")
    def test_run_cancellable_terminates_process_group_on_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            script = base / "hang.sh"
            script.write_text(
                "#!/usr/bin/env bash\n"
                "echo $$ > \"$1\"\n"
                "sleep 30\n",
                encoding="utf-8",
            )
            script.chmod(0o755)
            pidfile = base / "pid"
            start = time.monotonic()

            def cancelled():
                if not pidfile.exists():
                    return False
                text = pidfile.read_text(encoding="utf-8").strip()
                return text.isdigit()

            with self.assertRaises(Processing.ConversionCancelled):
                Processing._run_cancellable(
                    [str(script), str(pidfile)], is_cancelled=cancelled, poll_interval=0.02
                )
            self.assertLess(time.monotonic() - start, 5)
            pid = int(pidfile.read_text(encoding="utf-8").strip())
            deadline = time.monotonic() + 2
            alive = True
            while time.monotonic() < deadline:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    alive = False
                    break
                time.sleep(0.05)
            self.assertFalse(alive, f"child process {pid} was not terminated")

    @unittest.skipUnless(os.name == "posix", "process-group test is POSIX-specific")
    def test_convert_song_cancellation_terminates_hanging_sx(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pidfile = base / "sx.pid"
            fake_sx = base / "fake_sx.sh"
            fake_sx.write_text(
                "#!/usr/bin/env bash\n"
                "echo $$ > \"$FAKE_SX_PIDFILE\"\n"
                "sleep 30\n",
                encoding="utf-8",
            )
            fake_sx.chmod(0o755)
            source = base / "song.wav"
            source.write_bytes(b"not-real-audio")
            env = {
                "BPSS_CACHE_DIR": str(base / "cache"),
                "FAKE_SX_PIDFILE": str(pidfile),
            }

            def cancelled():
                if not pidfile.exists():
                    return False
                return pidfile.read_text(encoding="utf-8").strip().isdigit()

            with mock.patch.dict(os.environ, env, clear=False):
                with self.assertRaises(Processing.ConversionCancelled):
                    Processing.convertSong(
                        str(source),
                        "TESTSTREAM",
                        {"audio": str(fake_sx), "match": False, "normalize": False},
                        "song",
                        None,
                        is_cancelled=cancelled,
                    )
            pid = int(pidfile.read_text(encoding="utf-8").strip())
            deadline = time.monotonic() + 2
            alive = True
            while time.monotonic() < deadline:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    alive = False
                    break
                time.sleep(0.05)
            self.assertFalse(alive, f"sx process {pid} was not terminated")

    def test_convert_song_failing_stub_raises_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_sx = base / "fail_sx.sh"
            fake_sx.write_text("#!/usr/bin/env bash\necho bad >&2\nexit 7\n", encoding="utf-8")
            fake_sx.chmod(0o755)
            source = base / "song.wav"
            source.write_bytes(b"not-real-audio")
            env = {"BPSS_CACHE_DIR": str(base / "cache")}
            with mock.patch.dict(os.environ, env, clear=False):
                with self.assertRaisesRegex(RuntimeError, "sx failed with exit code 7"):
                    Processing.convertSong(
                        str(source),
                        "TESTSTREAM",
                        {"audio": str(fake_sx), "match": False, "normalize": False},
                        "song",
                        None,
                    )

    def test_convert_song_uses_wine_for_pe_sx(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_sx = base / "sx.exe"
            fake_sx.write_bytes(b"MZ")
            source = base / "song.wav"
            source.write_bytes(b"not-real-audio")
            env = {"BPSS_CACHE_DIR": str(base / "cache")}
            staged_base = base / "stage" / "out_abc"
            staged_base.parent.mkdir(parents=True)

            def fake_run(command, is_cancelled=None, poll_interval=0.05, env=None, timeout=None):
                self.assertEqual(command[0], "/usr/bin/wine")
                self.assertEqual(command[1], str(fake_sx))
                self.assertIn(r"Z:\safe\song.wav", command)
                self.assertIn(r"-=Z:\safe\out_abc", command)
                self.assertEqual(env["WINEPREFIX"], str(base / "prefix"))
                self.assertIsNone(timeout)
                (staged_base.parent / "out_abc.SNR").write_bytes(b"snr")
                (staged_base.parent / "out_abc.SNS").write_bytes(b"sns")
                return Processing.subprocess.CompletedProcess(command, 0, "", "")

            prep = {
                "prefix": str(base / "prefix"),
                "wine": "/usr/bin/wine",
                "env": {"WINEPREFIX": str(base / "prefix")},
                "input_path": str(source),
                "input_windows": r"Z:\safe\song.wav",
                "staged_input": False,
                "output_base": str(staged_base),
                "output_canonical": str(base / "unused"),
                "output_windows": r"Z:\safe\out_abc",
                "staged_output": True,
                "cleanup": [],
            }
            with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
                Processing.WineTools, "looks_like_pe", return_value=True
            ), mock.patch.object(
                Processing.WineTools, "prepare_sx_invocation", return_value=prep
            ), mock.patch.object(
                Processing, "_run_cancellable", side_effect=fake_run
            ):
                Processing.convertSong(
                    str(source),
                    "TESTSTREAM",
                    {"audio": str(fake_sx), "match": False, "normalize": False},
                    "song",
                    None,
                )
                work_dir = Processing.Platform.work_dir()
                self.assertEqual((work_dir / "TESTSTREAM.snr").read_bytes(), b"snr")
                self.assertEqual((work_dir / "TESTSTREAM.sns").read_bytes(), b"sns")
            self.assertEqual(list(staged_base.parent.glob("out_abc.*")), [])

    def test_convert_song_wine_failure_uses_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_sx = base / "sx.exe"
            fake_sx.write_bytes(b"MZ")
            source = base / "song.wav"
            source.write_bytes(b"not-real-audio")
            env = {"BPSS_CACHE_DIR": str(base / "cache")}
            prepared = {
                "prefix": str(base / "prefix"),
                "wine": "/usr/bin/wine",
                "env": {"WINEPREFIX": str(base / "prefix")},
                "input_path": str(source),
                "input_windows": r"Z:\safe\song.wav",
                "output_base": str(base / "out"),
                "output_windows": r"Z:\safe\out",
                "staged_output": False,
                "cleanup": [],
            }
            failed = Processing.subprocess.CompletedProcess(
                ["/usr/bin/wine"], 53, "", "err:module:import_dll Library msvcp140.dll not found"
            )
            with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
                Processing.WineTools, "looks_like_pe", return_value=True
            ), mock.patch.object(
                Processing.WineTools, "prepare_sx_invocation", return_value=prepared
            ), mock.patch.object(
                Processing, "_run_cancellable", return_value=failed
            ), mock.patch.object(
                Processing.WineTools.Platform, "append_log", return_value=base / "wine.log"
            ):
                with self.assertRaisesRegex(RuntimeError, "missing Microsoft runtime DLL") as ctx:
                    Processing.convertSong(
                        str(source),
                        "TESTSTREAM",
                        {"audio": str(fake_sx), "match": False, "normalize": False},
                        "song",
                        None,
                    )
            self.assertIn("vcrun2015", str(ctx.exception))
            self.assertIn("Full log", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
