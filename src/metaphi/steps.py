from __future__ import annotations

import contextlib
import json
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterator
from pathlib import Path

NAMES = frozenset(
    [
        "history",
        "setup",
        "setup_proposals",
        "setup_build",
        "setup_test",
        "tip",
        "commits",
        "build",
        "test",
        "offline",
        "services",
    ]
)


Watch = Callable[[str, str, dict], None]


class Steps:
    """Where a run's time goes: each step's seconds, summed by name, one line per step in `path`, and each step's
    begin and end told to `watch` as ("begin" or "end", name, fields)."""

    def __init__(self, path: Path | None = None, watch: Watch | None = None):
        self.path, self.watch, self.total, self.lock = path, watch, defaultdict(float), threading.Lock()

    @contextlib.contextmanager
    def step(self, name: str, **seen: object) -> Iterator[None]:
        assert name in NAMES, name
        began = time.monotonic()
        if self.watch:
            self.watch("begin", name, seen)
        try:
            yield
        finally:
            took = time.monotonic() - began
            if self.watch:
                self.watch("end", name, seen)
            with self.lock:
                self.total[name] += took
                if self.path:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    with self.path.open("a") as f:
                        f.write(
                            json.dumps({**seen, "step": name, "seconds": round(took, 3), "time": round(time.time(), 3)})
                            + "\n"
                        )

    def add(self, other: Steps) -> None:
        with self.lock:
            for k, v in other.total.items():
                self.total[k] += v

    def spent(self) -> dict[str, float]:
        with self.lock:
            return dict(self.total)

    def seconds(self) -> dict[str, int]:
        with self.lock:
            return {k: round(v) for k, v in sorted(self.total.items())}

    def said(self) -> str:
        return ", ".join(f"{k} {v // 60}m{v % 60:02d}s" for k, v in self.seconds().items())


NONE = Steps()
