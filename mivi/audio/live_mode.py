"""Optional Gemini Live bidirectional voice session gated by Silero VAD."""

from __future__ import annotations

import asyncio
import queue
import re
import threading
import time
from collections import deque
from typing import Callable

import numpy as np
import sounddevice as sd
from google import genai
from google.genai import types

from mivi.audio.audio_io import AudioMode, SpeechGate, get_shared_vad
from mivi.core.logger_setup import get_logger

log = get_logger("live")
import mivi.core.config as _cfg
from mivi.core.config import (
    GEMINI_API_KEY,
    PRE_ROLL_SECONDS,
    SAMPLE_RATE,
    VAD_CHUNK_SAMPLES,
    VAD_SILENCE_STOP_SECONDS,
    is_configured_key,
)

_DEFAULT_OUTPUT_RATE = 24000
_RATE_RE = re.compile(r"rate=(\d+)", re.IGNORECASE)


def _parse_pcm_rate(mime_type: str | None) -> int:
    match = _RATE_RE.search(mime_type or "")
    if match:
        rate = int(match.group(1))
        if 8000 <= rate <= 48000:
            return rate
    return _DEFAULT_OUTPUT_RATE


def _friendly_live_error(exc: Exception) -> str:
    raw = str(exc or "").strip()
    low = raw.lower()
    if "429" in low or "resource_exhausted" in low or "quota" in low or "rate limit" in low:
        return "Gemini Live free-tier limit reached. Switched to standard mode."
    if "404" in low or "not found" in low or "not supported" in low:
        return f"Gemini Live model '{_cfg.GEMINI_LIVE_MODEL}' unavailable. Switched to standard mode."
    if "401" in low or "403" in low or "api key" in low or "permission" in low:
        return "Gemini API key rejected for Live Mode. Switched to standard mode."
    if "closed" in low or "disconnect" in low or "connection" in low:
        return "Gemini Live disconnected. Switched to standard mode."
    detail = raw.splitlines()[0][:100] if raw else type(exc).__name__
    return f"Gemini Live error ({detail}). Switched to standard mode."


class _AudioOutputQueue:
    """Thread-safe PCM playback buffer supporting instant barge-in clearing."""

    def __init__(self, sample_rate: int = _DEFAULT_OUTPUT_RATE) -> None:
        self._sample_rate = sample_rate
        self._queue: queue.Queue[bytes] = queue.Queue()
        self._lock = threading.Lock()
        self._stream: sd.RawOutputStream | None = None
        self._stop = threading.Event()
        self._playing = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def is_playing(self) -> bool:
        return self._playing.is_set() or not self._queue.empty()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="MiviLiveOut", daemon=True)
        self._thread.start()

    def enqueue(self, pcm_bytes: bytes, sample_rate: int = _DEFAULT_OUTPUT_RATE) -> None:
        if not pcm_bytes or self._stop.is_set():
            return
        if sample_rate != self._sample_rate:
            with self._lock:
                self._sample_rate = sample_rate
                self._close_stream_locked()
        self._queue.put(pcm_bytes)

    def clear(self) -> None:
        """Immediately flush queued audio (barge-in or server interruption)."""
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        with self._lock:
            stream = self._stream
            if stream is not None:
                try:
                    stream.abort()
                    stream.start()
                except Exception:
                    self._close_stream_locked()
        self._playing.clear()

    def stop(self) -> None:
        self._stop.set()
        self.clear()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.5)
        with self._lock:
            self._close_stream_locked()

    def _close_stream_locked(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
            except Exception:
                pass
            try:
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def _ensure_stream(self) -> sd.RawOutputStream | None:
        with self._lock:
            if self._stream is not None:
                return self._stream
            try:
                stream = sd.RawOutputStream(
                    samplerate=self._sample_rate,
                    channels=1,
                    dtype="int16",
                )
                stream.start()
                self._stream = stream
                return stream
            except Exception as exc:
                print(f"[LIVE] Speaker open error: {exc}")
                return None

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                chunk = self._queue.get(timeout=0.05)
            except queue.Empty:
                self._playing.clear()
                continue
            self._playing.set()
            stream = self._ensure_stream()
            if stream is None:
                continue
            try:
                stream.write(chunk)
            except Exception:
                with self._lock:
                    self._close_stream_locked()


class LiveModeSession:
    """Bidirectional Gemini Live audio session with Silero VAD + proximity gating."""

    def __init__(
        self,
        on_state: Callable[[str, str, str], None],
        on_error: Callable[[str], None],
        on_level: Callable[[float], None] | None = None,
        speech_gate: SpeechGate | None = None,
        audio_manager=None,
    ) -> None:
        self._on_state = on_state
        self._on_error = on_error
        self._on_level = on_level
        self._speech_gate = speech_gate
        self._audio_manager = audio_manager
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._output = _AudioOutputQueue()
        self._level = 0.0
        self._user_transcript = ""
        self._model_transcript = ""

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    @property
    def level(self) -> float:
        return self._level

    def start(self) -> bool:
        if self.is_running:
            return True
        if not is_configured_key(GEMINI_API_KEY):
            self._on_error("GEMINI_API_KEY is missing in .env. Switched to standard mode.")
            return False
        self._stop.clear()
        self._user_transcript = ""
        self._model_transcript = ""
        self._thread = threading.Thread(target=self._thread_main, name="MiviLiveMode", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        self._output.stop()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=3.0)
        self._level = 0.0

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._run_session())
        except Exception as exc:
            if not self._stop.is_set():
                msg = _friendly_live_error(exc)
                print(f"[LIVE] {msg}")
                self._output.stop()
                self._on_error(msg)
        finally:
            self._output.stop()
            self._level = 0.0

    async def _run_session(self) -> None:
        client = genai.Client(api_key=GEMINI_API_KEY)
        config = types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            system_instruction=(
                "You are Mivi, a concise, friendly Windows desktop voice companion. "
                "Keep spoken replies brief, warm, and natural."
            ),
        )
        self._on_state("thinking", "", "Connecting to Gemini Live...")
        self._output.start()

        async with client.aio.live.connect(model=_cfg.GEMINI_LIVE_MODEL, config=config) as session:
            if self._stop.is_set():
                return
            self._on_state("listening", "", "Live Mode — Listening...")
            send_task = asyncio.create_task(self._send_mic_loop(session))
            recv_task = asyncio.create_task(self._receive_loop(session))
            try:
                done, pending = await asyncio.wait(
                    {send_task, recv_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for task in done:
                    exc = task.exception()
                    if exc is not None and not self._stop.is_set():
                        raise exc
            finally:
                for task in (send_task, recv_task):
                    if not task.done():
                        task.cancel()

    async def _send_mic_loop(self, session) -> None:
        loop = asyncio.get_running_loop()
        mic_queue: asyncio.Queue[np.ndarray] = asyncio.Queue(maxsize=48)
        gate = self._speech_gate if self._speech_gate is not None else SpeechGate(vad=get_shared_vad())
        gate.reset()
        max_preroll_chunks = max(1, round(PRE_ROLL_SECONDS * SAMPLE_RATE / VAD_CHUNK_SAMPLES))
        preroll: deque[bytes] = deque(maxlen=max_preroll_chunks)
        speaking_turn = False
        last_speech_at = 0.0

        def on_audio(indata: np.ndarray, frames=None, time_info=None, status=None) -> None:
            del frames, time_info, status
            chunk = np.asarray(indata, dtype=np.int16).reshape(-1, 1).copy()
            try:
                loop.call_soon_threadsafe(mic_queue.put_nowait, chunk)
            except (asyncio.QueueFull, RuntimeError):
                pass

        stream = None
        if self._audio_manager is not None:
            self._audio_manager.set_mode(AudioMode.LIVE_MODE, live_cb=on_audio)
        else:
            stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="int16",
                blocksize=VAD_CHUNK_SAMPLES,
                callback=on_audio,
            )
            stream.start()
        try:
            while not self._stop.is_set():
                try:
                    chunk = await asyncio.wait_for(mic_queue.get(), timeout=0.1)
                except asyncio.TimeoutError:
                    if speaking_turn and (time.monotonic() - last_speech_at) >= VAD_SILENCE_STOP_SECONDS:
                        speaking_turn = False
                        gate.reset()
                        await session.send_realtime_input(audio_stream_end=True)
                    continue

                is_speech, level = gate.is_speech(chunk)
                self._level = level
                if self._on_level is not None:
                    self._on_level(level)
                pcm_bytes = chunk.astype(np.int16).tobytes()
                now = time.monotonic()

                if is_speech:
                    last_speech_at = now
                    if not speaking_turn:
                        speaking_turn = True
                        # Local barge-in: speaking interrupts Gemini Live playback immediately.
                        if self._output.is_playing:
                            self._output.clear()
                        self._user_transcript = ""
                        self._model_transcript = ""
                        self._on_state("listening", "", "Listening...")
                        for pre in preroll:
                            await session.send_realtime_input(
                                audio=types.Blob(data=pre, mime_type=f"audio/pcm;rate={SAMPLE_RATE}")
                            )
                        preroll.clear()
                    await session.send_realtime_input(
                        audio=types.Blob(data=pcm_bytes, mime_type=f"audio/pcm;rate={SAMPLE_RATE}")
                    )
                elif speaking_turn:
                    await session.send_realtime_input(
                        audio=types.Blob(data=pcm_bytes, mime_type=f"audio/pcm;rate={SAMPLE_RATE}")
                    )
                    if (now - last_speech_at) >= VAD_SILENCE_STOP_SECONDS:
                        speaking_turn = False
                        gate.reset()
                        await session.send_realtime_input(audio_stream_end=True)
                else:
                    preroll.append(pcm_bytes)
        finally:
            if self._audio_manager is not None:
                self._audio_manager.set_mode(AudioMode.PAUSED)
            if stream is not None:
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass

    async def _receive_loop(self, session) -> None:
        async for message in session.receive():
            if self._stop.is_set():
                return
            server = getattr(message, "server_content", None)
            if server is None:
                continue

            if getattr(server, "interrupted", False):
                self._output.clear()
                self._model_transcript = ""
                self._on_state("listening", self._user_transcript, "Listening...")
                continue

            in_tx = getattr(server, "input_transcription", None)
            if in_tx and getattr(in_tx, "text", None):
                self._user_transcript = (self._user_transcript + in_tx.text).strip()[-180:]
                self._on_state("listening", self._user_transcript, "Listening...")

            out_tx = getattr(server, "output_transcription", None)
            if out_tx and getattr(out_tx, "text", None):
                self._model_transcript = (self._model_transcript + out_tx.text).strip()[-220:]
                self._on_state("speaking", self._user_transcript, self._model_transcript)

            model_turn = getattr(server, "model_turn", None)
            if model_turn and getattr(model_turn, "parts", None):
                for part in model_turn.parts:
                    inline = getattr(part, "inline_data", None)
                    if inline and getattr(inline, "data", None):
                        rate = _parse_pcm_rate(getattr(inline, "mime_type", None))
                        self._output.enqueue(bytes(inline.data), sample_rate=rate)
                        self._on_state(
                            "speaking",
                            self._user_transcript,
                            self._model_transcript or "Speaking...",
                        )
                    elif getattr(part, "text", None) and not self._model_transcript:
                        self._model_transcript = str(part.text).strip()[:220]
                        self._on_state("speaking", self._user_transcript, self._model_transcript)

            if getattr(server, "turn_complete", False):
                while self._output.is_playing and not self._stop.is_set():
                    await asyncio.sleep(0.05)
                if not self._stop.is_set():
                    self._on_state("listening", "", "Live Mode — Listening...")
