"""Self-test for the configured sx.exe conversion pipeline."""

from __future__ import annotations

import math
import os
import shlex
import struct
import subprocess
import time
import wave
from pathlib import Path

import Platform
import Processing
import WineTools


def create_test_wav(path: Path, duration: float = 0.05, sample_rate: int = 44100) -> Path:
    path = Path(path)
    Platform.ensure_dir(path.parent)
    sample_count = max(1, int(sample_rate * duration))
    frames = bytearray()
    for index in range(sample_count):
        value = int(12000 * math.sin(2.0 * math.pi * 440.0 * index / sample_rate))
        frames.extend(struct.pack("<h", value))
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(bytes(frames))
    return path


def _write_selftest_log(command, returncode, stdout, stderr, outcome):
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    text = (
        f"[{timestamp}] sx self-test: {outcome}\n"
        f"command: {shlex.join([str(part) for part in command]) if command else ''}\n"
        f"exit: {returncode}\n"
        f"stdout:\n{stdout or ''}\n"
        f"stderr:\n{stderr or ''}\n\n"
    )
    path = Platform.append_log("sx_selftest.log", text)
    return str(path) if path else None


def run_sx_self_test(settings, *, timeout: float = 60.0, is_cancelled=None) -> dict:
    work_dir = Platform.work_dir() / "selftest"
    wav_path = work_dir / "selftest_input.wav"
    out_base = work_dir / "selftest_out"
    sx_path = os.path.abspath((settings or {}).get("audio", "") or "")
    command = []
    output_base = out_base
    cleanup_paths = []
    staged_output = False
    result_payload = {"ok": False, "message": "", "log_path": None, "wine_used": False}

    if not sx_path or not os.path.isfile(sx_path):
        result_payload["message"] = f"sx executable was not found: {sx_path or '(not configured)'}"
        result_payload["log_path"] = _write_selftest_log(command, None, "", "", "missing sx executable")
        return result_payload

    try:
        Platform.ensure_dir(work_dir)
        Processing.cleanup_stream_outputs(out_base)
        create_test_wav(wav_path)
        use_wine = (not Platform.is_windows()) and WineTools.looks_like_pe(sx_path)
        result_payload["wine_used"] = use_wine

        if use_wine:
            prep = WineTools.prepare_sx_invocation(wav_path, out_base)
            output_base = Path(prep["output_base"])
            cleanup_paths = list(prep.get("cleanup", []))
            staged_output = bool(prep.get("staged_output"))
            if staged_output:
                Processing.cleanup_stream_outputs(output_base)
            input_arg = prep["input_windows"]
            output_arg = prep["output_windows"]
            cmd = [prep["wine"], sx_path]
            env = prep["env"]
        else:
            input_arg = str(wav_path)
            output_arg = str(out_base)
            cmd = [sx_path]
            env = None

        command = cmd + [
            "-sndplayer",
            "-ealayer3_int",
            "-vbr100",
            "-playlocstream",
            input_arg,
            f"-={output_arg}",
        ]
        try:
            proc = Processing._run_cancellable(
                command,
                is_cancelled=is_cancelled,
                env=env,
                timeout=timeout,
            )
        except Processing.ConversionCancelled:
            result_payload["message"] = "sx conversion self-test was canceled."
            result_payload["cancelled"] = True
            result_payload["log_path"] = _write_selftest_log(command, None, "", "", "canceled")
            return result_payload
        except subprocess.TimeoutExpired:
            if use_wine:
                diagnostic = WineTools.classify_sx_failure(
                    -1,
                    "",
                    "",
                    sx_path=sx_path,
                    prefix=prep.get("prefix"),
                    timed_out=True,
                )
                log_path = WineTools.log_sx_failure(diagnostic, command)
                result_payload.update(
                    category=diagnostic["category"],
                    message=WineTools.format_sx_failure(diagnostic, log_path),
                    log_path=log_path,
                )
            else:
                result_payload["category"] = "timeout"
                result_payload["message"] = f"sx conversion self-test timed out after {timeout} seconds."
                result_payload["log_path"] = _write_selftest_log(command, None, "", "", "timeout")
            return result_payload

        if proc.returncode != 0:
            if use_wine:
                diagnostic = WineTools.classify_sx_failure(
                    proc.returncode,
                    proc.stdout,
                    proc.stderr,
                    sx_path=sx_path,
                    prefix=prep.get("prefix"),
                )
                log_path = WineTools.log_sx_failure(diagnostic, command)
                result_payload.update(
                    category=diagnostic["category"],
                    message=WineTools.format_sx_failure(diagnostic, log_path),
                    log_path=log_path,
                )
            else:
                result_payload["category"] = "sx_error"
                result_payload["message"] = (
                    f"sx conversion self-test failed with exit code {proc.returncode}."
                    + (f"\n{Processing._process_tail(proc)}" if Processing._process_tail(proc) else "")
                )
                result_payload["log_path"] = _write_selftest_log(
                    command, proc.returncode, proc.stdout, proc.stderr, "sx failed"
                )
            return result_payload

        try:
            Processing.find_sx_outputs(output_base)
        except RuntimeError as exc:
            result_payload["category"] = "missing_output"
            result_payload["message"] = f"sx exited successfully but did not produce expected outputs: {exc}"
            result_payload["log_path"] = _write_selftest_log(
                command, proc.returncode, proc.stdout, proc.stderr, "missing outputs"
            )
            return result_payload

        result_payload["ok"] = True
        result_payload["message"] = "sx conversion self-test succeeded."
        result_payload["log_path"] = _write_selftest_log(
            command, proc.returncode, proc.stdout, proc.stderr, "success"
        )
        return result_payload
    except Exception as exc:
        result_payload["message"] = f"sx conversion self-test failed: {exc}"
        result_payload["category"] = "exception"
        result_payload["log_path"] = _write_selftest_log(command, None, "", str(exc), "exception")
        return result_payload
    finally:
        for cleanup_path in cleanup_paths:
            try:
                Path(cleanup_path).unlink(missing_ok=True)
            except OSError:
                pass
        if staged_output:
            Processing.cleanup_stream_outputs(output_base)
        Processing.cleanup_stream_outputs(out_base)
        try:
            wav_path.unlink(missing_ok=True)
        except OSError:
            pass
