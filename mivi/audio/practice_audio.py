"""Optional low-memory Windows playback for the local tanpura recording."""
from __future__ import annotations

import ctypes
import os
import threading

_lock = threading.Lock()
_stop = None


def start_drone(path):
    global _stop
    if os.name != "nt" or not path.is_file() or '"' in str(path):
        return False
    with _lock:
        if _stop is not None:
            return False
        stop = _stop = threading.Event()

    def play():
        global _stop
        send = ctypes.windll.winmm.mciSendStringW
        send.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p]
        send.restype = ctypes.c_uint

        def command(value):
            result = ctypes.create_unicode_buffer(128)
            error = send(value, result, len(result), None)
            if error:
                raise OSError(f"Media playback error {error}")
            return result.value

        opened = False
        try:
            command(f'open "{path}" type mpegvideo alias mivi_tanpura')
            opened = True
            command("play mivi_tanpura")
            while not stop.wait(5):
                if command("status mivi_tanpura mode") == "stopped":
                    command("play mivi_tanpura from 0")
        except OSError as exc:
            print(f"[BANSURI] Local drone unavailable: {exc}")
        finally:
            if opened:
                try:
                    command("close mivi_tanpura")
                except OSError:
                    pass
            with _lock:
                if _stop is stop:
                    _stop = None

    threading.Thread(target=play, daemon=True, name="MiviTanpura").start()
    return True


def stop_drone():
    with _lock:
        if _stop is not None:
            _stop.set()
