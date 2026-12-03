"""The live view of runs measuring in the background: one block a run, a bar of its work done, the time it may still
take and a checklist of its steps, read from the run's status and journal on this machine. A block has one left
margin, marks in one column, labels in the next, and counts right-aligned under the percent."""

from __future__ import annotations

import os
import re
import shutil
import textwrap
import time
from pathlib import Path
from typing import IO, Any

from metaphi import codeval_runs, palette
from metaphi.codebase_checks import about

SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
MARGIN = "  "
BAR = (8, 32)  # the bar's least and most width: it takes what the terminal leaves
LEFT = len("at most 23 h 55 min left")  # the room kept for the time left, so the bar never moves
FRAME_S = 0.25
ENDED = frozenset(["done", "sent", "held", "failed", "stopped", "paused"])
CLOSED = "Closed the view; measuring goes on. `kennet codeval` brings it back."


def progress(home: Path, now: float) -> dict[str, Any]:
    """Where the run in `home` stands: its name, state, the share of its work done, the most time left (`left`), and
    its work, each kind asked and done. The work is the latest commit and at most `commits_most` past commits, which
    the server says with each batch. The time left is those still to run at the pace the finished ones set on this
    machine, from the latest commit's end to the last commit's (a mean, so it does not swing with each commit); None
    until a past commit has finished. `filed` says the profile was computed and filed; `run` and `test` are the run's
    id and whether it is a test run, as the status keeps them."""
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
    return {
        "name": name,
        "state": state,
        "share": share,
        "left": left,
        "units": units,
        "error": st.get("error"),
        "filed": (home / codeval_runs.PROFILE).exists(),
        "run": st.get("run"),
        "test": bool(st.get("test")),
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


# Each step of a run, in progress or still to come, and done. Each is true when shown: the first two are the local
# profile pass, ticked once the profile is filed; the last is ticked by the end of the run, which says it in words.
LABELS = {
    "read": ("Reading the history", "Read the history"),
    "stores": ("Mapping stores and their writers", "Mapped stores and their writers"),
    "setup": ("Setting up the build", "Set up the build"),
    "tip": ("Building and testing the latest commit", "Built and tested the latest commit"),
    "commits": ("Testing past commits", "Tested past commits"),
    "submit": ("Submit the assessment", "Assessment submitted"),
}
LABEL = max(len(label) for pair in LABELS.values() for label in pair)


def most_left(seconds: float) -> str:
    """The time a run may still take, said as the most it is: the server may stop it sooner."""
    said = about(seconds)
    return f"{said} left" if not said.startswith("about ") else "at most " + said.removeprefix("about ") + " left"


def render(view: dict[str, Any], frame: int, stream: IO[str], cols: int = 80) -> list[str]:
    """The lines of one run's view at `frame`, none wider than a terminal of `cols` columns: the name, the bar, the
    percent and the time left, each at a column that holds from frame to frame; then the steps, the done ones ticked,
    the one under way spinning, the rest dim. A run that ended reads as submitted, with its id, and what its owner
    hears next; a test run hears nothing."""
    from metaphi.cli import RECEIVED

    def paint(text: str, tone: str | None, bold: bool = False) -> str:
        return palette.paint(text, tone, stream, bold)

    name, state = view["name"], view["state"]
    if state == "failed":
        return [
            (
                f"{MARGIN}{paint('✗', 'no')} {name}: {view['error'] or 'the run failed'}. "
                "`kennet codeval` goes on where it stopped."
            )
        ]
    if state in ("stopped", "paused", "held"):
        return [f"{MARGIN}{name}: stopped. `kennet codeval` goes on where it stopped."]
    inner = cols - 1 - len(MARGIN)
    body = inner - len("✓ ")  # the labels' column, to the last one
    room = inner - len("  ") - len("  100%   ") - LEFT
    if len(name) > max(room - BAR[0], 1):
        name = name[: max(room - BAR[0], 1) - 1] + "…"
    width = max(BAR[0], min(BAR[1], room - len(name)))
    full = round(view["share"] * width)
    bar = paint("━" * full, "accent") + paint("─" * (width - full), "dim")
    head = f"{MARGIN}{paint(name, None, bold=True)}  {bar}  {round(view['share'] * 100):>3}%"
    if state in ("done", "sent"):
        run = view["run"] or ""
        said, tail = [LABELS["submit"][1] + (f" ({run})" if run else "")], " as a test run." if view["test"] else "."
        said = [said[0], tail.strip()] if view["test"] and len(said[0] + tail) > body else [said[0] + tail]
        if not view["test"]:
            parts = [RECEIVED] if len(RECEIVED) <= body else re.split(r"(?<=\.) ", RECEIVED)
            said += [line for part in parts for line in textwrap.wrap(part, body)]
        said = [line.replace(run, paint(run, "accent")) for line in said]
        return [head, f"{MARGIN}{paint('✓', 'ok')} {said[0]}", *(f"{MARGIN}  {line}" for line in said[1:])]
    lines = [head + (paint(f"   {most_left(view['left'])}", "dim") if view["left"] is not None else "")]
    edge = len(name) + 2 + width + 2 + 4  # where the percent ends: counts end there too, room allowing
    filed = int(view["filed"])
    spun = False
    for kind, asked, done in [
        ("read", 1, filed),
        ("stores", 1, filed),
        *(view["units"] or [("setup", 1, 0)]),
        ("submit", 1, 0),
    ]:
        doing, did = LABELS[kind]
        count = f"{done:>{len(str(asked))}} / {asked}" if kind == "commits" else ""
        if done >= asked:
            mark, label, tone = paint("✓", "ok"), did, None
        elif not spun:
            mark, label, tone, spun = paint(SPIN[frame % len(SPIN)], "accent"), doing, None, True
        else:
            mark, label, tone = paint("·", "dim"), doing, "dim"
        gap = max(edge, 2 + LABEL + 2 + len(count)) - 2 - len(label) - len(count) if count else 0
        active = done < asked and tone is None
        lines.append(f"{MARGIN}{mark} {paint(label, tone)}{' ' * gap}{paint(count, None if active else 'dim')}")
    return lines


def watch(homes: list[Path], stream: IO[str]) -> None:
    """Draw the runs in `homes` in place until each ends: a blank line, each run's block with a blank line between,
    and a blank line once all have ended. Each frame is one write over the last, with the cursor hidden, and the
    cursor is shown again however the view ends; Ctrl-C closes the view and leaves the runs measuring."""
    drawn, frame = 0, 0
    stream.write("\x1b[?25l")
    try:
        while True:
            now = time.time()
            cols = shutil.get_terminal_size().columns
            views = [progress(h, now) for h in homes]
            over = all(v["state"] in ENDED for v in views)
            lines = [line for v in views for line in ("", *render(v, frame, stream, cols))] + ([""] if over else [])
            stream.write((f"\x1b[{drawn}F" if drawn else "") + "".join(f"{line}\x1b[K\n" for line in lines) + "\x1b[J")
            stream.flush()
            drawn = len(lines)
            if over:
                return
            frame += 1
            time.sleep(FRAME_S)
    except KeyboardInterrupt:
        stream.write("\n" + MARGIN + palette.paint(CLOSED, "dim", stream) + "\n\n")
    finally:
        stream.write("\x1b[?25h")
        stream.flush()
