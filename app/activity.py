from __future__ import annotations

import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any


class ActivityTracker:
    """Thread-safe, in-memory feed of what the agent is doing right now."""

    def __init__(self, limit: int = 80):
        self._lock = threading.Lock()
        self._events: deque[dict[str, Any]] = deque(maxlen=limit)
        self._sequence = 0

    def add(self, kind: str, message: str) -> None:
        with self._lock:
            self._sequence += 1
            self._events.appendleft(
                {
                    "id": self._sequence,
                    "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "kind": kind,
                    "message": message,
                }
            )

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._events)[: max(1, limit)]
