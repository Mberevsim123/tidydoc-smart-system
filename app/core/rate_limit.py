import threading
import time
from collections import defaultdict, deque

from .errors import TooManyRequests


class RateLimiter:
    """Sliding window kept in memory. Run several server processes? Swap this for Redis."""

    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, seconds: int) -> None:
        moment = time.monotonic()
        with self._lock:
            if len(self._events) > 50_000:
                recent = {k: v for k, v in self._events.items() if v and v[-1] > moment - 3600}
                self._events = defaultdict(deque, recent)
            events = self._events[key]
            while events and events[0] <= moment - seconds:
                events.popleft()
            if len(events) >= limit:
                minutes = max(1, round((events[0] + seconds - moment) / 60))
                raise TooManyRequests(f"Too many attempts. Please try again in about {minutes} min.")
            events.append(moment)

    def reset(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)
