"""Supervise local collectors without storing payloads or exception text."""

from __future__ import annotations

from dataclasses import dataclass
import threading
import time
from typing import Any, Callable

DEADLINES = {
    "heartbeat": 15,
    "catalog": 300,
    "sampler": 300,
    "links": 60,
    "observer": 20,
    "mitigations": 60,
}


@dataclass
class _Health:
    due: float
    runs: int = 0
    late: int = 0
    failure: str | None = None


class Cancellation:
    """Track work between polling waits. Deliberate sleep does not use up the work budget."""

    def __init__(self, stop: threading.Event, checkpoint: Callable[[float], None]):
        self._stop = stop
        self._checkpoint = checkpoint
        self._owner = threading.current_thread()

    def is_set(self) -> bool:
        return self._stop.is_set()

    def wait(self, timeout: float) -> bool:
        if threading.current_thread() is self._owner:
            self._checkpoint(timeout)
        return self._stop.wait(timeout)


class Collectors:
    def __init__(self, server: Any, *, clock: Callable[[], float] = time.monotonic):
        self.stop = threading.Event()
        self._clock = clock
        self._threads: list[threading.Thread] = []
        self._health: dict[str, _Health] = {}
        self._lock = threading.Lock()
        server.collector_health = self.health

    def health(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            now = self._clock()
            return {
                name: dict(runs=row.runs, missed=row.late, failure=row.failure, overdue=now > row.due)
                for name, row in self._health.items()
            }

    def start(
        self, name: str, target: Callable[..., None], *args: Any, deadline: float | None = None
    ) -> None:
        budget = DEADLINES.get(name, 60) if deadline is None else deadline
        with self._lock:
            if budget <= 0 or name in self._health or self.stop.is_set():
                raise ValueError("invalid collector registration")
            row = self._health[name] = _Health(self._clock() + budget)

        def checkpoint(delay: float) -> None:
            with self._lock:
                now = self._clock()
                row.runs += 1
                row.late += int(now > row.due)
                row.due = now + max(0, delay) + budget

        def run() -> None:
            try:
                target(*args, Cancellation(self.stop, checkpoint))
            except Exception as error:
                with self._lock:
                    row.failure = type(error).__name__
            else:
                if not self.stop.is_set():
                    with self._lock:
                        row.failure = "stopped"

        thread = threading.Thread(name="eden-" + name, target=run, daemon=True)
        self._threads.append(thread)
        thread.start()

    def close(self, timeout: float = 3) -> list[str]:
        self.stop.set()
        deadline = time.monotonic() + timeout
        for thread in self._threads:
            thread.join(max(0, deadline - time.monotonic()))
        return [thread.name for thread in self._threads if thread.is_alive()]
