import io
import os
import time

from metaphi import codeval_runs, codeval_view


def _run(home, **status):
    codeval_runs.keep_status(
        home,
        **{"name": "linenoise", "state": "measuring", **status},
        budget_h=2.0,
        hours_left=1.0,
        batch_at=time.time(),
        asked={"tip": True, "commits": [3, 7, 9], "edits": [["a.c", "cmp", 1], ["a.c", "cmp", 2]]},
    )
    ledger = codeval_runs.Run(home)
    ledger.put("linenoise", "tip", "", {})
    ledger.put("linenoise", "commit", 7, {})


def test_the_view_counts_the_batch_from_the_journal_and_the_time_from_the_status(tmp_path):
    _run(tmp_path)
    codeval_runs.keep_job(tmp_path, pid=os.getpid())
    view = codeval_view.progress(tmp_path, time.time())
    assert view["units"] == [("tip", 1, 1), ("commits", 3, 1), ("edits", 2, 0)]
    assert round(view["share"], 2) == 0.5 and round(view["left_h"], 2) == 1.0
    lines = codeval_view.render(view, 0, io.StringIO())
    assert lines[0].startswith("linenoise  " + "━" * 16 + "─" * 16 + "   50%   about 1 h left")
    assert lines[1].startswith("  ✓ Built and tested the latest commit")
    assert lines[2].startswith("  ⠋ Testing past commits") and lines[2].endswith("1 / 3")
    assert lines[3].startswith("  · Running test-strength edits") and lines[3].endswith("0 / 2")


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
