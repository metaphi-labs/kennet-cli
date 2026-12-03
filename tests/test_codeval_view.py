import io
import os
import time

from metaphi import cli, codeval_runs, codeval_view


def _run(home, **status):
    codeval_runs.keep_status(
        home,
        **{"name": "linenoise", "state": "measuring", "run": "cv_1", **status},
        commits_most=30,
        asked={"tip": True, "commits": [3, 7, 9]},
    )
    codeval_runs.keep_profile(home, {"tip": "a" * 40})
    ledger = codeval_runs.Run(home)
    ledger.put("linenoise", "tip", "", {})
    ledger.put("linenoise", "commit", 7, {})
    return ledger


def test_time_left_is_the_commits_left_at_the_pace_measured_here_never_the_cap(tmp_path, monkeypatch):
    codeval_runs.keep_status(tmp_path, name="linenoise", state="measuring", commits_most=30,
                             asked={"tip": True, "commits": [3, 7, 9]})  # fmt: skip
    codeval_runs.keep_job(tmp_path, pid=os.getpid())
    codeval_runs.keep_profile(tmp_path, {"tip": "a" * 40})
    ledger = codeval_runs.Run(tmp_path)
    for at, kind, key in ((1000.0, "tip", ""), (1600.0, "commit", 7)):  # the tip ends, then a commit every 10 min
        monkeypatch.setattr(codeval_runs.time, "time", lambda at=at: at)
        if kind == "commit":
            monkeypatch.undo()
            assert codeval_view.progress(tmp_path, 1500.0)["left"] is None, "no time until a past commit has finished"
            monkeypatch.setattr(codeval_runs.time, "time", lambda at=at: at)
        ledger.put("linenoise", kind, key, {})
    monkeypatch.setattr(codeval_runs.time, "time", lambda: 2200.0)
    ledger.put("linenoise", "commit", 3, {})
    monkeypatch.undo()
    view = codeval_view.progress(tmp_path, 2200.0)
    assert view["units"] == [("tip", 1, 1), ("commits", 30, 2)] and view["left"] == 28 * 600
    assert round(view["share"], 2) == round(3 / 31, 2)
    lines = codeval_view.render(view, 0, io.StringIO())
    assert lines[0].endswith("10%   at most 4 h 40 min left")
    assert lines[3] == "  ✓ Built and tested the latest commit"
    assert lines[4].startswith("  ⠋ Testing past commits") and lines[4].endswith(" 2 / 30")


def test_one_checklist_owns_the_run_each_step_true_when_shown(tmp_path):
    codeval_runs.keep_status(tmp_path, name="linenoise", state="measuring", run="cv_1")
    codeval_runs.keep_job(tmp_path, pid=os.getpid())
    reading = codeval_view.render(codeval_view.progress(tmp_path, time.time()), 0, io.StringIO())
    assert reading[1:3] == ["  ⠋ Reading the history", "  · Mapping stores and their writers"], "no profile is filed"
    _run(tmp_path)
    for cols in (100, 80, 60):
        lines = codeval_view.render(codeval_view.progress(tmp_path, time.time()), 2, io.StringIO(), cols)
        assert [line[:4] + line[4:].split("  ")[0] for line in lines[1:]] == [
            "  ✓ Read the history",
            "  ✓ Mapped stores and their writers",
            "  ✓ Built and tested the latest commit",
            "  ⠹ Testing past commits",
            "  · Submit the assessment",
        ]
        assert max(map(len, lines)) < cols
    codeval_runs.Run(tmp_path).put("linenoise", "commit", 9, {})
    for n in range(10, 20):
        codeval_runs.Run(tmp_path).put("linenoise", "commit", n, {})
    wider = codeval_view.render(codeval_view.progress(tmp_path, time.time()), 2, io.StringIO(), cols)
    assert wider[4].endswith("12 / 30") and len(wider[4]) == len(lines[4]), "the count holds its column"


def test_a_run_ends_as_submitted_declined_or_not_and_a_test_run_hears_nothing(tmp_path):
    ends = {}
    for state in ("done", "sent"):  # a decline is kept as done: it reads as any other end
        _run(tmp_path, state=state)
        ends[state] = codeval_view.render(codeval_view.progress(tmp_path, time.time()), 0, io.StringIO(), 100)
    assert ends["done"][1:] == ends["sent"][1:] == ["  ✓ Assessment submitted (cv_1).", "    " + cli.RECEIVED]
    assert " ".join(codeval_view.render(codeval_view.progress(tmp_path, 0), 0, io.StringIO(), 60)[2:]).split() == (
        cli.RECEIVED.split()
    ), "a narrow terminal wraps it, word for word"
    _run(tmp_path, state="done", test=True)
    test = codeval_view.render(codeval_view.progress(tmp_path, time.time()), 0, io.StringIO(), 100)
    assert test[1:] == ["  ✓ Assessment submitted (cv_1) as a test run."]


def test_the_view_ends_with_the_run(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "100")
    _run(tmp_path, state="done")
    out = io.StringIO()
    codeval_view.watch([tmp_path], out)
    said = out.getvalue().replace("\x1b[K", "")
    assert said.startswith("\x1b[?25l\n  linenoise") and "100%" in said, "the cursor is hidden; a blank line leads"
    assert said.endswith(f"  ✓ Assessment submitted (cv_1).\n    {cli.RECEIVED}\n\n\x1b[J\x1b[?25h"), "and shown again"


def test_a_run_whose_job_is_gone_reads_as_stopped(tmp_path):
    _run(tmp_path)
    codeval_runs.keep_job(tmp_path, pid=2**22 + 1)
    view = codeval_view.progress(tmp_path, time.time())
    assert view["state"] == "paused"
    assert codeval_view.render(view, 0, io.StringIO()) == [
        "  linenoise: stopped. `kennet codeval` goes on where it stopped."
    ]


def test_a_job_launched_and_not_yet_started_reads_as_measuring(tmp_path):
    _run(tmp_path)
    codeval_runs.keep_job(tmp_path, started=time.time(), pid=None)
    assert codeval_view.progress(tmp_path, time.time())["state"] == "measuring"
