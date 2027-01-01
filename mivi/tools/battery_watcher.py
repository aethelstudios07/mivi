"""Low-frequency battery checks with one alert per low-battery discharge."""
import threading

import psutil

from mivi.core.config import BATTERY_ALERT_PERCENT, BATTERY_CHECK_SECONDS


class BatteryWatcher:
    def __init__(self, notify, on_emotion=None):
        self._notify = notify
        self._on_emotion = on_emotion
        self._stop = threading.Event()
        self._thread = None
        self._alerted = False

    def check(self):
        try:
            battery = psutil.sensors_battery()
        except (OSError, NotImplementedError, AttributeError):
            battery = None
        if battery is not None:
            if battery.power_plugged or battery.percent >= BATTERY_ALERT_PERCENT + 5:
                self._alerted = False
            elif battery.power_plugged is False and battery.percent < BATTERY_ALERT_PERCENT and not self._alerted:
                self._alerted = True
                self._notify(round(battery.percent))
            if self._on_emotion and battery.power_plugged is False and battery.percent < 15:
                self._on_emotion("flicker", 900)
        if self._on_emotion:
            try:
                if psutil.virtual_memory().percent > 85:
                    self._on_emotion("stressed", 2000)
            except (OSError, NotImplementedError, AttributeError):
                pass

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="MiviBattery")
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            try:
                self.check()
            except Exception as exc:
                print(f"[BATTERY] {exc}")
            self._stop.wait(BATTERY_CHECK_SECONDS)

    def stop(self):
        self._stop.set()
