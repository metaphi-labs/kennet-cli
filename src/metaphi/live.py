from __future__ import annotations

import shutil
import threading
import time
from collections.abc import Callable
from typing import IO

from metaphi import palette

FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
BAR = 24


def clock_text(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {s:02d}s"


class Board:
    """One repository's commits as they run. On a terminal, a block redrawn in place: the stage, a bar, the units
    under way and the time left, with lines said printed above it. Anywhere else, each line as it comes."""

    def __init__(
        self,
        name: str,
        stream: IO[str] | None,
        say: Callable[[str], None],
        clock: Callable[[], float] = time.monotonic,
        tick: float = 0.125,
    ):
        self.live = _terminal(stream)
        self.name, self.stream, self._say, self.clock = name, stream if self.live else None, say, clock
        self.title, self.total, self.built, self.failed = "", 0, 0, 0
        self.running: dict[str, float] = {}
        self.left, self.began, self.drawn, self.frame = "", clock(), 0, 0
        self.lock = threading.Lock()
        self.tick, self.stop = tick, threading.Event()
        self.thread: threading.Thread | None = None

    def _paint(self, text: str, tone: str | None, bold: bool = False) -> str:
        return palette.paint(text, tone, self.stream, bold) if self.stream else text

    def _lines(self) -> list[str]:
        if not self.title:
            return []
        done = self.built + self.failed
        fill = round(BAR * done / self.total) if self.total else 0
        bar = self._paint("━" * fill, "accent") + self._paint("─" * (BAR - fill), "dim")
        counts = f"{self.built} built" + (f", {self.failed} failed" if self.failed else "")
        head = (
            f"{self._paint(FRAMES[self.frame % len(FRAMES)], 'accent')} {self.name} · {self.title}  "
            f"{bar}  {done}/{self.total} · {counts}"
        )
        now = self.clock()
        units = [self._paint(f"    {k}  {clock_text(now - t)}", "dim") for k, t in sorted(self.running.items())]
        foot = self._paint(f"    {clock_text(now - self.began)} in" + (f" · {self.left}" if self.left else ""), "dim")
        return [head, *units, foot]

    def _draw(self) -> None:
        if not self.stream:
            return
        width = max(20, shutil.get_terminal_size().columns - 1)
        out = f"\x1b[{self.drawn}F\x1b[J" if self.drawn else ""
        lines = self._lines()
        out += "".join(_cut(line, width) + "\n" for line in lines)
        self.drawn = len(lines)
        self.stream.write(out)
        self.stream.flush()

    def _loop(self, tick: float) -> None:
        while not self.stop.wait(tick):
            with self.lock:
                self.frame += 1
                self._draw()

    def _clear(self) -> None:
        if self.live and self.drawn and self.stream:
            self.stream.write(f"\x1b[{self.drawn}F\x1b[J")
            self.stream.flush()
            self.drawn = 0

    def say(self, line: str) -> None:
        with self.lock:
            self._clear()
            self._say(line)
            if self.live:
                self._draw()

    def stage(self, title: str, total: int) -> None:
        with self.lock:
            self.title, self.total, self.built, self.failed, self.began = title, total, 0, 0, self.clock()
            self.running.clear()
            self.left = ""
        if self.live and not self.thread:
            self.stop.clear()
            self.thread = threading.Thread(target=self._loop, args=(self.tick,), daemon=True)
            self.thread.start()

    def begin(self, label: str) -> None:
        with self.lock:
            self.running[label] = self.clock()

    def end(self, label: str, built: bool, line: str, left: str = "") -> None:
        with self.lock:
            self.running.pop(label, None)
            self.built, self.failed = self.built + built, self.failed + (not built)
            self.left = left
            if not self.live:
                self._say(line + (f" · {left}" if left else ""))

    def close(self, line: str | None = None) -> None:
        self.stop.set()
        if self.thread:
            self.thread.join()
            self.thread = None
        with self.lock:
            self._clear()
            self.title = ""
            if line:
                self._say(line)


SAID = {  # what a step says as it begins, and while it runs on
    "setup_build": ("setup try {turn} of {of}: building {where}", "setup try {turn} of {of}: build still running"),
    "setup_test": ("setup try {turn} of {of}: testing", "setup try {turn} of {of}: tests still running"),
    "tip": ("", "the latest commit is still building and testing"),
}


class Progress:
    """A `Steps` watcher that says what a repository's setup and tip are doing: a line as each step it names begins,
    and, where `stream` is not a terminal, a line each `every` seconds nothing else was said while a step runs on."""

    def __init__(
        self,
        name: str,
        say: Callable[[str], None],
        stream: IO[str] | None,
        every: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.name, self._say, self.every, self.clock = name, say, every, clock
        self.running: list[tuple[str, str, float]] = []
        self.last = clock()
        self.lock, self.stop, self.quiet = threading.Lock(), threading.Event(), not _terminal(stream)
        self.thread: threading.Thread | None = None

    def say(self, line: str) -> None:
        self.last = self.clock()
        self._say(f"{self.name}: {line}")

    def __call__(self, event: str, step: str, seen: dict) -> None:
        if step not in SAID:
            return
        line, still = (x.format(**seen) for x in SAID[step])
        with self.lock:
            if event == "begin":
                self.running.append((step, still, self.clock()))
                if line:
                    self.say(line)
                if self.quiet and not self.thread:
                    self.thread = threading.Thread(target=self._loop, daemon=True)
                    self.thread.start()
            else:
                self.running = [r for r in self.running if r[0] != step]

    def _loop(self) -> None:
        while not self.stop.wait(min(self.every, 5.0)):
            with self.lock:
                if self.running and self.clock() - self.last >= self.every:
                    _step, still, began = self.running[-1]
                    self.say(f"{still}, {int(self.clock() - began) // 60}m elapsed")

    def close(self) -> None:
        self.stop.set()
        if self.thread:
            self.thread.join()
            self.thread = None


def _terminal(stream: IO[str] | None) -> bool:
    try:
        return bool(stream and stream.isatty())
    except (ValueError, OSError):
        return False


def _cut(line: str, width: int) -> str:
    seen, out, i = 0, [], 0
    while i < len(line):
        if line[i] == "\x1b":
            j = line.find("m", i)
            out.append(line[i : j + 1])
            i = j + 1
            continue
        if seen >= width:
            i += 1
            continue
        out.append(line[i])
        seen += 1
        i += 1
    return "".join(out)


__all__ = ["Board", "Progress", "clock_text"]
