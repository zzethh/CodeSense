from __future__ import annotations

import os
import threading
import time
from collections import defaultdict, deque
from typing import Optional


def default_limits() -> dict[str, tuple[int, int]]:
    e = os.environ.get
    return {"chat": (int(e("CODESENSE_RATE_CHAT_PER_MIN", "30")), 60),
            "analysis": (int(e("CODESENSE_RATE_ANALYSIS_PER_MIN", "10")), 60),
            "ingest": (int(e("CODESENSE_RATE_INGEST_PER_HOUR", "5")), 3600),
            "register": (int(e("CODESENSE_RATE_REGISTER_PER_HOUR", "10")), 3600)}


class RateLimiter:
    def __init__(self, limits: Optional[dict[str, tuple[int, int]]] = None):
        self.limits = limits or default_limits()
        self._hits: dict[tuple[str, str], deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, name: str, key: str) -> Optional[int]:
        limit, window = self.limits[name]
        now = time.monotonic()
        with self._lock:
            q = self._hits[(name, key)]
            while q and now - q[0] >= window:
                q.popleft()
            if len(q) >= limit:
                return max(1, int(window - (now - q[0])) + 1)
            q.append(now)
        return None
