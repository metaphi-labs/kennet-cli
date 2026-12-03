import io
import os
import time

from metaphi import codeval_runs, codeval_view


def _run(home, **status):
    codeval_runs.keep_status(
        home,
        **{"name": "linenoise", "state": "measuring", **status},
        commits_most=30,
        asked={"tip": True, "commits": [3, 7, 9]},
    )
    ledger = codeval_runs.Run(home)
    ledger.put("linenoise", "tip", "", {})
    ledger.put("linenoise", "commit", 7, {})
    return ledger


def test_time_left_is_the_commits_left_at_the_pace_measured_here_never_the_cap(tmp_path, monkeypatch):
    codeval_runs.keep_status(tmp_path, name="linenoise", state="measuring", commits_most=30,
                             asked={"tip": True, "commits": [3, 7, 9]})  # fmt: skip
    codeval_runs.keep_job(tmp_path, pid=os.getpid())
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
    assert lines[1].startswith("  ✓ Built and tested the latest commit")
    assert lines[2].startswith("  ⠋ Testing past commits") and lines[2].endswith("2 / 30")


def test_the_view_ends_with_the_run(tmp_path):
    _run(tmp_path, state="done")
    out = io.StringIO()
    codeval_view.watch([tmp_path], out)
    assert out.getvalue().endswith("✓ Measured. You can close this terminal.\n") and "100%" in out.getvalue()


def test_a_run_whose_job_is_gone_reads_as_stopped(tmp_path):
    _run(tmp_path)
    codeval_runs.keep_job(tmp_path, pid=2**22 + 1)
    view = codeval_view.progress(tmp_path, time.time())
    assert view["state"] == "paused"
    assert codeval_view.render(view, 0, io.StringIO()) == [
        "linenoise: stopped. `kennet codeval` goes on where it stopped."
    ]


def test_a_job_launched_and_not_yet_started_reads_as_measuring(tmp_path):
    _run(tmp_path)
    codeval_runs.keep_job(tmp_path, started=time.time(), pid=None)
    assert codeval_view.progress(tmp_path, time.time())["state"] == "measuring"
