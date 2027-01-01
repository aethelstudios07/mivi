"""Hands-free FFmpeg screen recording, shared-stream voice memos, and screen utilities."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import numpy as np
import soundfile as sf

import mivi.core.config as _cfg
from mivi.core.logger_setup import get_logger

log = get_logger("capture")

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_MISSING_FFMPEG_MSG = "FFmpeg not found on PATH. Install ffmpeg or use region recording (Win+Shift+R)."

_audio_manager: Any = None
_indicator_cb: Callable[[bool, str], None] | None = None
_caps_lock = threading.Lock()
_cached_caps: tuple[str, bool, bool] | None = None  # (ffmpeg_path, has_ddagrab, has_h264_qsv)


def set_audio_manager(audio_manager: Any) -> None:
    """Register the shared AudioManager so memos/screen audio never open a second stream."""
    global _audio_manager
    _audio_manager = audio_manager


def set_recording_indicator_callback(callback: Callable[[bool, str], None] | None) -> None:
    """Register a pill UI callback invoked with (active, 'screen'|'memo')."""
    global _indicator_cb
    _indicator_cb = callback


def _emit_indicator(active: bool, kind: str) -> None:
    cb = _indicator_cb
    if cb is not None:
        try:
            cb(bool(active), str(kind))
        except Exception:
            pass


def _probe_ffmpeg(ffmpeg_path: str) -> tuple[bool, bool]:
    """Detect ddagrab filter and h264_qsv encoder once per FFmpeg binary path."""
    global _cached_caps
    with _caps_lock:
        if _cached_caps is not None and _cached_caps[0] == ffmpeg_path:
            return _cached_caps[1], _cached_caps[2]
    has_ddagrab = False
    has_qsv = False
    try:
        filt = subprocess.run(
            [ffmpeg_path, "-hide_banner", "-filters"],
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
            creationflags=_CREATE_NO_WINDOW,
        )
        has_ddagrab = "ddagrab" in (filt.stdout or "")
    except Exception:
        has_ddagrab = False
    try:
        enc = subprocess.run(
            [ffmpeg_path, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
            creationflags=_CREATE_NO_WINDOW,
        )
        has_qsv = "h264_qsv" in (enc.stdout or "")
    except Exception:
        has_qsv = False
    with _caps_lock:
        _cached_caps = (ffmpeg_path, has_ddagrab, has_qsv)
    log.info("[TOOL] FFmpeg capabilities | ddagrab=%s h264_qsv=%s", has_ddagrab, has_qsv)
    return has_ddagrab, has_qsv


def _get_active_window_rect() -> tuple[int, int, int, int] | None:
    """Return DPI-aware, monitor-clamped, even (x, y, width, height) for last non-Mivi window."""
    if os.name != "nt":
        return None
    try:
        import win32api
        import win32con
        import win32gui
        import mivi.tools.tools as tools

        ctx = tools.get_active_window_context()
        hwnd = int(ctx.get("hwnd") or 0)
        if not hwnd or not win32gui.IsWindow(hwnd):
            return None
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        mon = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
        info = win32api.GetMonitorInfo(mon)
        ml, mt, mr, mb = info.get("Monitor", (left, top, right, bottom))
        clamped_l = max(ml, left)
        clamped_t = max(mt, top)
        clamped_r = min(mr, right)
        clamped_b = min(mb, bottom)
        width = clamped_r - clamped_l
        height = clamped_b - clamped_t
        width -= width % 2
        height -= height % 2
        if width < 32 or height < 32:
            return None
        return int(clamped_l), int(clamped_t), int(width), int(height)
    except Exception as exc:
        log.warning("[TOOL] Failed to read active window rect: %s", exc)
        return None


def _build_ffmpeg_command(
    ffmpeg_path: str,
    out_path: Path,
    *,
    mode: str,
    fps: int,
    use_ddagrab: bool,
    use_qsv: bool,
    rect: tuple[int, int, int, int] | None = None,
) -> list[str]:
    cmd = [ffmpeg_path, "-y", "-hide_banner", "-loglevel", "warning"]
    if mode == "active" and rect is not None:
        ox, oy, w, h = rect
        cmd.extend([
            "-f", "gdigrab",
            "-framerate", str(fps),
            "-offset_x", str(ox),
            "-offset_y", str(oy),
            "-video_size", f"{w}x{h}",
            "-i", "desktop",
        ])
    elif use_ddagrab:
        cmd.extend(["-f", "lavfi", "-i", f"ddagrab=framerate={fps}"])
    else:
        cmd.extend(["-f", "gdigrab", "-framerate", str(fps), "-i", "desktop"])

    if use_qsv:
        if use_ddagrab:
            cmd.extend(["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "23"])
        else:
            cmd.extend(["-vf", "format=nv12", "-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "23"])
    else:
        if use_ddagrab:
            cmd.extend(["-vf", "hwdownload,format=bgra,format=yuv420p"])
        cmd.extend(["-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p"])
    cmd.extend(["-movflags", "+faststart", str(out_path)])
    return cmd


class ScreenRecorder:
    """Thread-safe FFmpeg screen recorder with clean 'q' finalization and optional mic tap."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._out_path: Path | None = None
        self._started_at = 0.0
        self._mode = "full"
        self._fps = 30
        self._with_audio = False
        self._backend = ""
        self._encoder = ""
        self._stderr_lines: deque[str] = deque(maxlen=40)
        self._stderr_thread: threading.Thread | None = None
        self._audio_chunks: list[np.ndarray] = []
        self._audio_lock = threading.Lock()
        self._audio_tap_attached = False
        self._dnd_enabled_by_us = False
        self._ffmpeg_path = ""

    def _is_running_unlocked(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def is_recording(self) -> bool:
        with self._lock:
            return self._is_running_unlocked()

    def _drain_stderr(self, pipe) -> None:
        try:
            for line in iter(pipe.readline, b""):
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    self._stderr_lines.append(text)
        except Exception:
            pass

    def _on_audio_chunk(self, chunk: np.ndarray) -> None:
        with self._audio_lock:
            if len(self._audio_chunks) < 120_000:  # ~1 hour safety cap at 32ms/chunk
                self._audio_chunks.append(chunk.copy())

    def _attach_audio_tap(self) -> bool:
        if _audio_manager is None or not hasattr(_audio_manager, "add_frame_tap"):
            return False
        with self._audio_lock:
            self._audio_chunks = []
        _audio_manager.add_frame_tap("screen_audio", self._on_audio_chunk)
        self._audio_tap_attached = True
        return True

    def _detach_audio_tap(self) -> list[np.ndarray]:
        if self._audio_tap_attached and _audio_manager is not None and hasattr(_audio_manager, "remove_frame_tap"):
            _audio_manager.remove_frame_tap("screen_audio")
        self._audio_tap_attached = False
        with self._audio_lock:
            chunks = list(self._audio_chunks)
            self._audio_chunks = []
        return chunks

    def _spawn_and_verify(
        self,
        cmd: list[str],
        *,
        out_path: Path,
        wait_s: float = 0.6,
    ) -> tuple[subprocess.Popen | None, str]:
        self._stderr_lines.clear()
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                shell=False,
                creationflags=_CREATE_NO_WINDOW,
            )
        except OSError as exc:
            return None, str(exc)

        if proc.stderr is not None:
            t = threading.Thread(
                target=self._drain_stderr,
                args=(proc.stderr,),
                name="MiviFFmpegStderr",
                daemon=True,
            )
            t.start()
            self._stderr_thread = t

        time.sleep(wait_s)
        if proc.poll() is not None:
            if self._stderr_thread is not None:
                self._stderr_thread.join(timeout=0.5)
            tail = " | ".join(list(self._stderr_lines)[-5:]) or f"FFmpeg exited with code {proc.returncode}."
            try:
                if out_path.exists():
                    out_path.unlink(missing_ok=True)
            except OSError:
                pass
            return None, tail
        return proc, ""

    def start(
        self,
        mode: str = "full",
        fps: int | None = None,
        with_audio: bool = False,
    ) -> dict[str, Any]:
        clean_mode = (mode or "full").strip().lower()
        if clean_mode not in {"full", "active"}:
            clean_mode = "full"
        target_fps = int(fps if fps is not None else _cfg.CAPTURE_DEFAULT_FPS)
        target_fps = max(5, min(60, target_fps))

        with self._lock:
            if self._is_running_unlocked():
                return {
                    "ok": False,
                    "verified": False,
                    "reason": "A screen recording is already in progress.",
                    "data": self._status_data_unlocked(),
                }
            ffmpeg_path = shutil.which("ffmpeg")
            if not ffmpeg_path:
                return {
                    "ok": False,
                    "verified": False,
                    "reason": _MISSING_FFMPEG_MSG,
                    "data": {},
                }

            rec_dir = Path(_cfg.RECORDINGS_DIR)
            rec_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            out_path = rec_dir / f"screen_{stamp}.mp4"

            rect = None
            if clean_mode == "active":
                rect = _get_active_window_rect()
                if rect is None:
                    return {
                        "ok": False,
                        "verified": False,
                        "reason": "Couldn't read the active window bounds for recording.",
                        "data": {},
                    }

            has_ddagrab, has_qsv = _probe_ffmpeg(ffmpeg_path)
            use_ddagrab = clean_mode == "full" and has_ddagrab
            use_qsv = bool(_cfg.CAPTURE_PREFER_HW_ENCODER and has_qsv)

            primary_cmd = _build_ffmpeg_command(
                ffmpeg_path,
                out_path,
                mode=clean_mode,
                fps=target_fps,
                use_ddagrab=use_ddagrab,
                use_qsv=use_qsv,
                rect=rect,
            )
            backend = "ddagrab" if use_ddagrab else "gdigrab"
            encoder = "h264_qsv" if use_qsv else "libx264"

            proc, err = self._spawn_and_verify(primary_cmd, out_path=out_path, wait_s=0.6)
            if proc is None and (use_ddagrab or use_qsv):
                log.warning("[TOOL] FFmpeg %s+%s failed (%s); retrying with gdigrab+libx264.", backend, encoder, err)
                fallback_cmd = _build_ffmpeg_command(
                    ffmpeg_path,
                    out_path,
                    mode=clean_mode,
                    fps=target_fps,
                    use_ddagrab=False,
                    use_qsv=False,
                    rect=rect,
                )
                backend = "gdigrab"
                encoder = "libx264"
                proc, err = self._spawn_and_verify(fallback_cmd, out_path=out_path, wait_s=0.6)

            if proc is None:
                return {
                    "ok": False,
                    "verified": False,
                    "reason": err or "FFmpeg failed to start.",
                    "data": {},
                }

            audio_ok = False
            if with_audio:
                audio_ok = self._attach_audio_tap()

            self._proc = proc
            self._ffmpeg_path = ffmpeg_path
            self._out_path = out_path
            self._started_at = time.monotonic()
            self._mode = clean_mode
            self._fps = target_fps
            self._with_audio = audio_ok
            self._backend = backend
            self._encoder = encoder
            self._dnd_enabled_by_us = False

        if _cfg.CAPTURE_AUTO_DND_ON_RECORD:
            try:
                import mivi.tools.tools as tools
                ok_dnd, _ = tools.windows_setting("dnd_on")
                if ok_dnd:
                    self._dnd_enabled_by_us = True
            except Exception:
                pass

        _emit_indicator(True, "screen")
        log.info(
            "[TOOL] Screen recording started | path=%s mode=%s fps=%d backend=%s encoder=%s with_audio=%s",
            out_path, clean_mode, target_fps, backend, encoder, audio_ok,
        )
        suffix = " with mic audio" if audio_ok else ""
        return {
            "ok": True,
            "verified": True,
            "reason": "",
            "status": f"Screen recording started ({clean_mode}{suffix}).",
            "data": {
                "path": str(out_path),
                "mode": clean_mode,
                "fps": target_fps,
                "with_audio": audio_ok,
                "backend": backend,
                "encoder": encoder,
            },
        }

    def _mux_audio(self, ffmpeg_path: str, video_path: Path, chunks: list[np.ndarray]) -> tuple[bool, str]:
        if not chunks:
            return True, ""
        tmp_dir = Path(tempfile.gettempdir())
        wav_path = tmp_dir / f"mivi_screen_audio_{int(time.time() * 1000)}.wav"
        mux_path = video_path.with_name(f"{video_path.stem}_mux.mp4")
        try:
            audio = np.concatenate(chunks, axis=0)
            sf.write(str(wav_path), audio.reshape(-1, 1), _cfg.SAMPLE_RATE, format="WAV", subtype="PCM_16")
            cmd = [
                ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(video_path),
                "-i", str(wav_path),
                "-c:v", "copy",
                "-c:a", "aac",
                "-shortest",
                str(mux_path),
            ]
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=30,
                shell=False,
                creationflags=_CREATE_NO_WINDOW,
            )
            if res.returncode == 0 and mux_path.is_file() and mux_path.stat().st_size > 0:
                mux_path.replace(video_path)
                return True, ""
            mux_path.unlink(missing_ok=True)
            return False, (res.stderr or "Audio mux failed.").strip()[:200]
        except Exception as exc:
            mux_path.unlink(missing_ok=True)
            return False, str(exc)
        finally:
            wav_path.unlink(missing_ok=True)

    def stop(self) -> dict[str, Any]:
        with self._lock:
            proc = self._proc
            out_path = self._out_path
            started_at = self._started_at
            ffmpeg_path = self._ffmpeg_path or shutil.which("ffmpeg") or ""
            had_audio = self._with_audio
            restore_dnd = self._dnd_enabled_by_us
            self._proc = None
            self._out_path = None
            self._started_at = 0.0
            self._with_audio = False
            self._dnd_enabled_by_us = False

        if proc is None or out_path is None:
            return {
                "ok": False,
                "verified": False,
                "reason": "No active screen recording.",
                "data": {},
            }

        audio_chunks = self._detach_audio_tap() if had_audio else []
        try:
            if proc.poll() is None:
                if proc.stdin is not None:
                    try:
                        proc.stdin.write(b"q\n")
                        proc.stdin.flush()
                    except OSError:
                        pass
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    log.warning("[TOOL] FFmpeg did not exit on 'q' within 8s; terminating.")
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
        finally:
            _emit_indicator(False, "screen")
            if restore_dnd:
                try:
                    import mivi.tools.tools as tools
                    tools.windows_setting("dnd_off")
                except Exception:
                    pass

        duration_s = max(0.0, time.monotonic() - started_at)
        mux_note = ""
        if audio_chunks and ffmpeg_path and out_path.is_file():
            mux_ok, mux_err = self._mux_audio(ffmpeg_path, out_path, audio_chunks)
            if not mux_ok:
                mux_note = f" (video saved without audio: {mux_err})"

        if not out_path.is_file() or out_path.stat().st_size <= 0:
            return {
                "ok": False,
                "verified": False,
                "reason": f"Recording stopped, but output MP4 is missing or empty ({out_path.name}).",
                "data": {"path": str(out_path)},
            }

        size_mb = out_path.stat().st_size / (1024.0 * 1024.0)
        log.info(
            "[TOOL] Screen recording saved | path=%s duration=%.1fs size=%.2fMB%s",
            out_path, duration_s, size_mb, mux_note,
        )
        return {
            "ok": True,
            "verified": True,
            "reason": "",
            "status": f"Saved recording {out_path.name} ({duration_s:.1f}s, {size_mb:.2f} MB){mux_note}.",
            "data": {
                "path": str(out_path),
                "duration_s": round(duration_s, 2),
                "size_mb": round(size_mb, 2),
            },
        }

    def _status_data_unlocked(self) -> dict[str, Any]:
        running = self._is_running_unlocked()
        return {
            "recording": running,
            "path": str(self._out_path) if self._out_path else "",
            "duration_s": round(max(0.0, time.monotonic() - self._started_at), 2) if running else 0.0,
            "mode": self._mode if running else "",
            "fps": self._fps if running else 0,
            "with_audio": self._with_audio if running else False,
            "backend": self._backend if running else "",
            "encoder": self._encoder if running else "",
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            data = self._status_data_unlocked()
        msg = (
            f"Recording {data['mode']} screen ({data['duration_s']:.1f}s)."
            if data["recording"]
            else "No active screen recording."
        )
        return {"ok": True, "verified": True, "reason": "", "status": msg, "data": data}


class VoiceMemoRecorder:
    """Zero-contention voice memo recorder attached as a secondary AudioManager frame tap."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._recording = False
        self._chunks: list[np.ndarray] = []
        self._started_at = 0.0
        self._last_path: Path | None = None

    def is_recording(self) -> bool:
        with self._lock:
            return self._recording

    def _on_chunk(self, chunk: np.ndarray) -> None:
        with self._lock:
            if self._recording and len(self._chunks) < 120_000:
                self._chunks.append(chunk.copy())

    def start(self) -> dict[str, Any]:
        am = _audio_manager
        if am is None or not hasattr(am, "add_frame_tap"):
            return {
                "ok": False,
                "verified": False,
                "reason": "AudioManager is unavailable for voice memo recording.",
                "data": {},
            }
        with self._lock:
            if self._recording:
                return {
                    "ok": False,
                    "verified": False,
                    "reason": "A voice memo is already recording.",
                    "data": {"recording": True},
                }
            self._recording = True
            self._chunks = []
            self._started_at = time.monotonic()
        am.add_frame_tap("voice_memo", self._on_chunk)
        _emit_indicator(True, "memo")
        log.info("[AUDIO] Voice memo started on shared AudioManager tap.")
        return {
            "ok": True,
            "verified": True,
            "reason": "",
            "status": "Voice memo started.",
            "data": {"recording": True},
        }

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if not self._recording:
                return {
                    "ok": False,
                    "verified": False,
                    "reason": "No active voice memo recording.",
                    "data": {},
                }
            self._recording = False
            chunks = list(self._chunks)
            self._chunks = []
            started_at = self._started_at
            self._started_at = 0.0

        am = _audio_manager
        if am is not None and hasattr(am, "remove_frame_tap"):
            am.remove_frame_tap("voice_memo")
        _emit_indicator(False, "memo")

        if not chunks:
            return {
                "ok": False,
                "verified": False,
                "reason": "Voice memo captured no audio frames.",
                "data": {},
            }
        rec_dir = Path(_cfg.RECORDINGS_DIR)
        rec_dir.mkdir(parents=True, exist_ok=True)
        out_path = rec_dir / f"memo_{datetime.now().strftime('%Y%m%d_%H%M%S')}.wav"
        try:
            audio = np.concatenate(chunks, axis=0)
            sf.write(str(out_path), audio.reshape(-1, 1), _cfg.SAMPLE_RATE, format="WAV", subtype="PCM_16")
        except Exception as exc:
            return {"ok": False, "verified": False, "reason": f"Failed to save voice memo: {exc}", "data": {}}

        if not out_path.is_file() or out_path.stat().st_size <= 0:
            return {"ok": False, "verified": False, "reason": "Voice memo WAV was empty.", "data": {}}

        duration_s = max(0.0, time.monotonic() - started_at)
        size_kb = out_path.stat().st_size / 1024.0
        with self._lock:
            self._last_path = out_path
        log.info("[AUDIO] Voice memo saved | path=%s duration=%.1fs size=%.1fKB", out_path, duration_s, size_kb)
        return {
            "ok": True,
            "verified": True,
            "reason": "",
            "status": f"Saved voice memo {out_path.name} ({duration_s:.1f}s).",
            "data": {"path": str(out_path), "duration_s": round(duration_s, 2), "size_kb": round(size_kb, 1)},
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            rec = self._recording
            dur = round(max(0.0, time.monotonic() - self._started_at), 2) if rec else 0.0
            last = str(self._last_path) if self._last_path else ""
        return {
            "ok": True,
            "verified": True,
            "reason": "",
            "status": f"Recording voice memo ({dur:.1f}s)." if rec else "No active voice memo.",
            "data": {"recording": rec, "duration_s": dur, "last_path": last},
        }

    def transcribe_last(self) -> dict[str, Any]:
        with self._lock:
            memo_path = self._last_path
        if memo_path is None or not memo_path.is_file():
            rec_dir = Path(_cfg.RECORDINGS_DIR)
            memos = sorted(rec_dir.glob("memo_*.wav"), key=lambda p: p.stat().st_mtime, reverse=True) if rec_dir.is_dir() else []
            memo_path = memos[0] if memos else None
        if memo_path is None:
            return {
                "ok": False,
                "verified": False,
                "reason": "No voice memo found to transcribe.",
                "data": {},
            }
        try:
            import mivi.audio.audio_io as audio_io
            import pyperclip

            wav_bytes = memo_path.read_bytes()
            text = audio_io.transcribe_audio(wav_bytes, speech_started=True)
            if not text:
                return {
                    "ok": False,
                    "verified": False,
                    "reason": f"No speech detected in {memo_path.name}.",
                    "data": {"path": str(memo_path)},
                }
            notes_dir = Path(_cfg.NOTES_DIR)
            notes_dir.mkdir(parents=True, exist_ok=True)
            tx_path = notes_dir / f"memo_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
            tx_path.write_text(text + "\n", encoding="utf-8")
            try:
                pyperclip.copy(text)
            except Exception:
                pass
            preview = text if len(text) <= 80 else text[:77] + "..."
            return {
                "ok": True,
                "verified": True,
                "reason": "",
                "status": f"Transcribed & copied: {preview}",
                "data": {"path": str(memo_path), "transcript_path": str(tx_path), "transcript": text},
            }
        except Exception as exc:
            return {"ok": False, "verified": False, "reason": f"Transcription failed: {exc}", "data": {}}


_screen_recorder = ScreenRecorder()
_voice_memo = VoiceMemoRecorder()


def screen_recorder(
    action: str = "status",
    mode: str = "full",
    fps: int | None = None,
    with_audio: bool = False,
) -> dict[str, Any]:
    """Consolidated hands-free screen recording tool."""
    act = str(action or "status").strip().lower()
    if act == "start":
        return _screen_recorder.start(mode=mode, fps=fps, with_audio=bool(with_audio))
    if act == "stop":
        if _screen_recorder.is_recording():
            return _screen_recorder.stop()
        # Smart stop: if user says "stop recording" while only a voice memo is running, stop the memo.
        if _voice_memo.is_recording():
            return _voice_memo.stop()
        return _screen_recorder.stop()
    if act == "status":
        return _screen_recorder.status()
    if act == "region":
        try:
            import pyautogui
            pyautogui.hotkey("win", "shift", "r")
            return {
                "ok": True,
                "verified": True,
                "reason": "",
                "status": "Opened region video recorder (Win+Shift+R).",
                "data": {"shortcut": "win+shift+r"},
            }
        except Exception as exc:
            return {"ok": False, "verified": False, "reason": f"Couldn't launch region recorder: {exc}", "data": {}}
    if act == "open_latest":
        rec_dir = Path(_cfg.RECORDINGS_DIR)
        if not rec_dir.is_dir():
            return {"ok": False, "verified": False, "reason": "No recordings folder found yet.", "data": {}}
        if str(mode or "").lower() == "folder":
            try:
                os.startfile(str(rec_dir))
                return {"ok": True, "verified": True, "reason": "", "status": "Opened recordings folder.", "data": {"path": str(rec_dir)}}
            except OSError as exc:
                return {"ok": False, "verified": False, "reason": str(exc), "data": {}}
        files = sorted(rec_dir.glob("screen_*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not files:
            return {"ok": False, "verified": False, "reason": "No screen recordings found yet.", "data": {}}
        latest = files[0]
        try:
            os.startfile(str(latest))
            return {"ok": True, "verified": True, "reason": "", "status": f"Opened {latest.name}.", "data": {"path": str(latest)}}
        except OSError as exc:
            return {"ok": False, "verified": False, "reason": f"Couldn't open {latest.name}: {exc}", "data": {}}
    return {"ok": False, "verified": False, "reason": f"Unsupported screen_recorder action: {act}", "data": {}}


def voice_memo(action: str = "status") -> dict[str, Any]:
    """Consolidated shared-stream voice memo recorder."""
    act = str(action or "status").strip().lower()
    if act == "start":
        return _voice_memo.start()
    if act == "stop":
        return _voice_memo.stop()
    if act == "status":
        return _voice_memo.status()
    if act == "transcribe_last":
        return _voice_memo.transcribe_last()
    return {"ok": False, "verified": False, "reason": f"Unsupported voice_memo action: {act}", "data": {}}


def screen_utility(action: str = "region_snip") -> dict[str, Any]:
    """Consolidated companion utilities: region_snip, pick_color, copy_text."""
    act = str(action or "").strip().lower()
    if act == "region_snip":
        try:
            import pyautogui
            pyautogui.hotkey("win", "shift", "s")
            return {
                "ok": True,
                "verified": True,
                "reason": "",
                "status": "Opened Snipping Tool (Win+Shift+S).",
                "data": {"shortcut": "win+shift+s"},
            }
        except Exception as exc:
            return {"ok": False, "verified": False, "reason": f"Couldn't open Snipping Tool: {exc}", "data": {}}
    if act == "pick_color":
        try:
            import mss
            import pyperclip
            import win32api

            x, y = win32api.GetCursorPos()
            with mss.mss() as sct:
                shot = sct.grab({"left": int(x), "top": int(y), "width": 1, "height": 1})
                # mss raw pixel is BGRA (or RGB via .pixel(0, 0)).
                r, g, b = shot.pixel(0, 0)
            hex_color = f"#{r:02X}{g:02X}{b:02X}"
            rgb_str = f"rgb({r}, {g}, {b})"
            try:
                pyperclip.copy(hex_color)
            except Exception:
                pass
            return {
                "ok": True,
                "verified": True,
                "reason": "",
                "status": f"Copied {hex_color} ({rgb_str}).",
                "data": {"hex": hex_color, "rgb": rgb_str, "x": int(x), "y": int(y)},
            }
        except Exception as exc:
            return {"ok": False, "verified": False, "reason": f"Couldn't sample cursor color: {exc}", "data": {}}
    if act == "copy_text":
        try:
            import pyperclip
            import mivi.tools.vision_tools as vision_tools

            ok, extracted = vision_tools.describe_screen(
                "Extract ALL visible text verbatim. Return only the extracted text with no commentary."
            )
            if not ok or not str(extracted or "").strip():
                return {
                    "ok": False,
                    "verified": False,
                    "reason": str(extracted or "No text extracted from screen."),
                    "data": {},
                    "untrusted": True,
                }
            text = str(extracted).strip()
            try:
                pyperclip.copy(text)
            except Exception:
                pass
            preview = text if len(text) <= 80 else text[:77] + "..."
            return {
                "ok": True,
                "verified": True,
                "reason": "",
                "status": f"Copied screen text: {preview}",
                "data": {"text": text},
                "untrusted": True,
            }
        except Exception as exc:
            return {"ok": False, "verified": False, "reason": f"Screen text extraction failed: {exc}", "data": {}}
    return {"ok": False, "verified": False, "reason": f"Unsupported screen_utility action: {act}", "data": {}}


def stop_active_recording() -> dict[str, Any]:
    """Stop whichever recording (screen or voice memo) is currently active."""
    if _screen_recorder.is_recording():
        return _screen_recorder.stop()
    if _voice_memo.is_recording():
        return _voice_memo.stop()
    return {"ok": False, "verified": False, "reason": "No active recording.", "data": {}}


def shutdown_all_recordings() -> None:
    """Cleanly stop/finalize active screen recordings and voice memos on exit."""
    try:
        if _screen_recorder.is_recording():
            _screen_recorder.stop()
    except Exception as exc:
        log.warning("[ERROR] Shutdown screen recorder cleanup failed: %s", exc)
    try:
        if _voice_memo.is_recording():
            _voice_memo.stop()
    except Exception as exc:
        log.warning("[ERROR] Shutdown voice memo cleanup failed: %s", exc)
