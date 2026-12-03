"""The live view of runs measuring in the background: a bar of each run's work done, the time it may still take, and
a line per kind of work, read from the run's status and journal on this machine."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import IO, Any

from metaphi import codeval_runs, palette
from metaphi.codebase_checks import about

SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
WIDTH = 32
FRAME_S = 0.25
ENDED = frozenset(["done", "sent", "held", "failed", "stopped", "paused"])
CLOSED = "Closed the view; measuring goes on. `kennet codeval` brings it back."


def progress(home: Path, now: float) -> dict[str, Any]:
    """Where the run in `home` stands: its name, state, the share of its work done, the most time left (`left`), and
    its work, each kind asked and done. The work is the latest commit and at most `commits_most` past commits, which
    the server says with each batch. The time left is those still to run at the pace the finished ones set on this
    machine, from the latest commit's end to the last commit's (a mean, so it does not swing with each commit); None
    until a past commit has finished."""
    st, job = codeval_runs.status(home), codeval_runs.job(home)
    name = st.get("name") or job.get("name") or home.name
    state = st.get("state") or "measuring"
    if state not in ENDED and not codeval_runs.in_flight(home) and not _alive(job):
        state = "paused"
    asked, most = st.get("asked") or {}, st.get("commits_most")
    units: list[tuple[str, int, int]] = []
    share, left = (1.0 if state in ("done", "sent") else 0.0), None
    if asked:
        ledger = codeval_runs.Run(home)
        tipped = ledger.finished(name, "tip")
        ended = ledger.finished(name, "commit")
        if asked.get("tip") or tipped:
            units.append(("tip", 1, int(bool(tipped) or ledger.get(name, "tip") is not None)))
        if isinstance(most, int) and most > 0:
            units.append(("commits", most, min(len(ended), most)))
            if state not in ("done", "sent"):
                share = min((units[0][2] + len(ended)) / (1 + most), 0.99)
            start = tipped[-1] if tipped else None
            gaps = len(ended) if start is not None else len(ended) - 1
            if gaps > 0 and len(ended) < most:
                pace = (ended[-1] - (start if start is not None else ended[0])) / gaps
                left = max(pace * (most - len(ended)) - (now - ended[-1]), 0.0)
    return {"name": name, "state": state, "share": share, "left": left, "units": units, "error": st.get("error")}


def _alive(job: dict[str, Any]) -> bool:
    """Whether the run's job is running, or launched and not yet started: it writes its pid when it starts."""
    pid = job.get("pid")
    if pid is None:
        return bool(job.get("started"))
    if not isinstance(pid, int):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


LABELS = {
    "tip": ("Building and testing the latest commit", "Built and tested the latest commit"),
    "commits": ("Testing past commits", "Tested past commits"),
}


def most_left(seconds: float) -> str:
    """The time a run may still take, said as the most it is: the server may stop it sooner."""
    said = about(seconds)
    return f"{said} left" if not said.startswith("about ") else "at most " + said.removeprefix("about ") + " left"


def render(view: dict[str, Any], frame: int, stream: IO[str]) -> list[str]:
    """The lines of one run's view at `frame`."""
    name, state = view["name"], view["state"]
    if state == "failed":
        return [
            palette.paint("✗", "no", stream) + f" {name}: {view['error'] or 'the run failed'}. "
            "`kennet codeval` goes on where it stopped."
        ]
    if state in ("stopped", "paused", "held"):
        return [f"{name}: stopped. `kennet codeval` goes on where it stopped."]
    full = round(view["share"] * WIDTH)
    bar = palette.paint("━" * full, "accent", stream) + palette.paint("─" * (WIDTH - full), "dim", stream)
    pct = f"{round(view['share'] * 100):>3}%"
    if state in ("done", "sent"):
        return [f"{name}  {bar}  {pct}", palette.paint("✓", "ok", stream) + " Measured. You can close this terminal."]
    lines = [f"{name}  {bar}  {pct}" + (f"   {most_left(view['left'])}" if view["left"] is not None else "")]
    if not view["units"]:
        return [*lines, f"  {SPIN[frame % len(SPIN)]} Setting up the build"]
    spun = False
    for kind, asked, done in view["units"]:
        doing, did = LABELS[kind]
        count = f"{done} / {asked}" if kind != "tip" else ""
        if done >= asked:
            mark, label = palette.paint("✓", "ok", stream), did
        elif not spun:
            mark, label, spun = palette.paint(SPIN[frame % len(SPIN)], "accent", stream), doing, True
        else:
            mark, label = palette.paint("·", "dim", stream), doing
        lines.append(f"  {mark} {label:<40}{count}".rstrip())
    return lines


def watch(homes: list[Path], stream: IO[str]) -> None:
    """Draw the runs in `homes` in place until each ends; Ctrl-C closes the view and leaves the runs measuring."""
    drawn, frame = 0, 0
    try:
        while True:
            now = time.time()
            views = [progress(h, now) for h in homes]
            lines = [line for v in views for line in render(v, frame, stream)]
            stream.write((f"\x1b[{drawn}F\x1b[J" if drawn else "") + "\n".join(lines) + "\n")
            stream.flush()
            drawn = len(lines)
            if all(v["state"] in ENDED for v in views):
                return
            frame += 1
            time.sleep(FRAME_S)
    except KeyboardInterrupt:
        stream.write("\n" + palette.paint(CLOSED, "dim", stream) + "\n")
        stream.flush()
