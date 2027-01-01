"""Small persistent reminder scheduler using a single background thread."""
from __future__ import annotations

import json
import math
import threading
import time
import uuid
from pathlib import Path

from mivi.core.config import NOTES_DIR


class ReminderStore:
    def __init__(self, path: Path):
        self.path = path
        self._condition = threading.Condition()
        self._stopped = False
        self._thread = None

    def _read(self):
        if not self.path.exists():
            return []
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise ValueError("Invalid reminders file.")
        return data

    def _write(self, items):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
        temp.replace(self.path)

    def add(self, text, minutes):
        text = str(text or "").strip()
        minutes = float(minutes)
        if not text or len(text) > 300 or not math.isfinite(minutes) or not 0 < minutes <= 525600:
            raise ValueError("Provide a reminder and a delay of up to one year.")
        item = {"id": uuid.uuid4().hex, "text": text, "due": time.time() + minutes * 60}
        with self._condition:
            items = self._read()
            self._write([*items, item])
            self._condition.notify_all()
        return item

    def pending(self):
        with self._condition:
            return sorted(self._read(), key=lambda item: item["due"])

    def start(self, notify):
        with self._condition:
            if self._thread and self._thread.is_alive():
                return
            self._stopped = False
            self._thread = threading.Thread(target=self._run, args=(notify,), daemon=True,
                                            name="MiviReminders")
            self._thread.start()

    def stop(self):
        with self._condition:
            self._stopped = True
            self._condition.notify_all()

    def _run(self, notify):
        while True:
            with self._condition:
                if self._stopped:
                    return
                try:
                    items = self.pending()
                    if not items:
                        self._condition.wait(30)
                        continue
                    delay = items[0]["due"] - time.time()
                    if delay > 0:
                        self._condition.wait(min(delay, 30))
                        continue
                    item = items[0]
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    print(f"[REMINDER] {exc}")
                    self._condition.wait(30)
                    continue
            try:
                if notify(item["text"]) is False:
                    continue
                with self._condition:
                    self._write([r for r in self._read() if r["id"] != item["id"]])
            except Exception as exc:
                print(f"[REMINDER] Alert failed: {exc}")
                with self._condition:
                    self._condition.wait(30)


store = ReminderStore(NOTES_DIR / "reminders.json")
