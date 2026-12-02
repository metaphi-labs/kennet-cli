"""The live view of runs measuring in the background: a bar of each run's time, and a line per kind of work in the
batch it is on, read from the run's status and journal on this machine."""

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
    """Where the run in `home` stands: its name, state, the share of its time used, the time left, and the units of
    its batch, each asked and done."""
    st, job = codeval_runs.status(home), codeval_runs.job(home)
    name = st.get("name") or job.get("name") or home.name
    state = st.get("state") or "measuring"
    if state not in ENDED and not codeval_runs.in_flight(home) and not _alive(job):
        state = "paused"
    asked = st.get("asked") or {}
    units: list[tuple[str, int, int]] = []
    if asked:
        ledger = codeval_runs.Run(home)
        if asked.get("tip"):
            units.append(("tip", 1, int(ledger.get(name, "tip") is not None)))
        if commits := asked.get("commits") or []:
            units.append(("commits", len(commits), sum(ledger.get(name, "commit", c) is not None for c in commits)))
        if edits := asked.get("edits") or []:
            units.append(("edits", len(edits), sum(ledger.get(name, "edit", list(e)) is not None for e in edits)))
    budget, left = float(st.get("budget_h") or 0), float(st.get("hours_left") or 0)
    gone = max(0.0, now - float(st.get("batch_at") or now)) / 3600
    share = 1.0 if state in ("done", "sent") else min((budget - left + gone) / budget, 0.99) if budget else 0.0
    return {
        "name": name,
        "state": state,
        "share": max(share, 0.0),
        "left_h": max(left - gone, 0.0),
        "units": units,
        "error": st.get("error"),
    }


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
    "edits": ("Running test-strength edits", "Ran test-strength edits"),
}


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
    left = about(view["left_h"] * 3600)
    lines = [f"{name}  {bar}  {pct}   {left} left"]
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
