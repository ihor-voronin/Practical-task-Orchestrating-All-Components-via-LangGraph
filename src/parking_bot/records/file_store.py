"""Text file with one confirmed reservation per line."""

from __future__ import annotations

import os
import threading
from pathlib import Path

from parking_bot.records.domain import ReservationRecord


class ReservationFile:
    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        # the server handles requests concurrently
        self._lock = threading.Lock()

    def check_writable(self) -> None:
        """Raises OSError if the file cannot be opened for writing."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(self._path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600))

    def _read(self) -> str:
        if not self._path.exists():
            return ""
        # a write cut off in the middle of a letter must not make the file unreadable
        return self._path.read_text(encoding="utf-8", errors="replace")

    def lines(self) -> list[str]:
        return self._read().splitlines()

    def append(self, record: ReservationRecord) -> bool:
        """Add the record. Returns False if the same line is already there."""
        line = record.line()
        with self._lock:
            text = self._read()
            if line in text.splitlines():
                return False
            if text and not text.endswith("\n"):
                # the last write was cut off, keep the new record on its own line
                line = "\n" + line
            self._path.parent.mkdir(parents=True, exist_ok=True)
            # customer data: readable by the owner only (ignored on Windows)
            descriptor = os.open(self._path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(descriptor, "a", encoding="utf-8", newline="\n") as file:
                file.write(line + "\n")
                file.flush()
                os.fsync(file.fileno())
        return True
