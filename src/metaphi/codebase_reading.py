from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

TAIL = 256_000


def _text(log: Path) -> str:
    try:
        with log.open("rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - TAIL))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _n(m: re.Match | None, group: str) -> int:
    return int(m.group(group)) if m and m.group(group) else 0


def _pytest(t: str) -> tuple[int, int] | None:
    lines = re.findall(r"^=+ (.*\d+ (?:passed|failed|errors?).*) in [\d.]+s.*=+$", t, re.MULTILINE)
    if not lines:
        return None
    got = dict.fromkeys(("passed", "failed", "error", "errors"), 0)
    for n, kind in re.findall(r"(\d+) (passed|failed|errors?)\b", lines[-1]):
        got[kind] += int(n)
    return got["passed"] + got["failed"] + got["error"] + got["errors"], got["passed"]


def _unittest(t: str) -> tuple[int, int] | None:
    ran = re.findall(r"^Ran (\d+) tests? in [\d.]+s\s*\n\s*\n(OK|FAILED \(([^)]*)\))", t, re.MULTILINE)
    if not ran:
        return None
    total, _, detail = ran[-1]
    bad = sum(int(n) for _, n in re.findall(r"(failures|errors)=(\d+)", detail))
    return int(total), int(total) - bad


def _last(pattern: str, t: str, total: str, *failed: str) -> tuple[int, int] | None:
    found = list(re.finditer(pattern, t, re.MULTILINE))
    if not found:
        return None
    m = found[-1]
    return _n(m, total), _n(m, total) - sum(_n(m, f) for f in failed)


def _go(t: str) -> tuple[int, int] | None:
    passed, failed = (
        len(re.findall(r"^\s*--- PASS: ", t, re.MULTILINE)),
        len(re.findall(r"^\s*--- FAIL: ", t, re.MULTILINE)),
    )
    if passed + failed:
        return passed + failed, passed
    ok, bad = (
        len(re.findall(r"^ok\s+\S+\s+[\d.]+s", t, re.MULTILINE)),
        len(re.findall(r"^FAIL\s+\S+\s+[\d.]+s", t, re.MULTILINE)),
    )
    return (ok + bad, ok) if ok + bad else None


def _meson(t: str) -> tuple[int, int] | None:
    ok = list(re.finditer(r"^Ok:\s+(\d+)\s*$", t, re.MULTILINE))
    if not ok:
        return None
    rest = t[ok[-1].start() :]
    bad = sum(
        int(m.group(1)) for m in re.finditer(r"^(?:Fail|Unexpected Pass|Timeout):\s+(\d+)\s*$", rest, re.MULTILINE)
    )
    return int(ok[-1].group(1)) + bad, int(ok[-1].group(1))


def _automake(t: str) -> tuple[int, int] | None:
    """Automake's test harness, summed over its summaries: PASS and XFAIL passed; FAIL, XPASS and ERROR failed."""
    blocks = list(re.finditer(r"^# TOTAL: +\d+\s*\n((?:# [A-Z]+: +\d+\s*\n?)+)", t, re.MULTILINE))
    if not blocks:
        return None
    got = {"PASS": 0, "XFAIL": 0, "FAIL": 0, "XPASS": 0, "ERROR": 0}
    for m in blocks:
        for k, n in re.findall(r"^# ([A-Z]+): +(\d+)", m.group(1), re.MULTILINE):
            if k in got:
                got[k] += int(n)
    passed = got["PASS"] + got["XFAIL"]
    return passed + got["FAIL"] + got["XPASS"] + got["ERROR"], passed


DEJAGNU = re.compile(
    r"^[ \t]*(?:# of )?(?P<k>expected[ \t]+(?:passes|failures)|unexpected[ \t]+(?:passes|successes|failures)|"
    r"unresolved[ \t]+testcases)[ \t]*:?[ \t]+(?P<n>\d+)[ \t]*$",
    re.MULTILINE | re.IGNORECASE,
)


def _dejagnu(t: str) -> tuple[int, int] | None:
    """DejaGnu's summaries ("# of expected passes", or "Expected passes:"), summed: expected passes and expected
    failures (XFAIL) passed; unexpected failures, unexpected passes (XPASS) and unresolved failed."""
    found = [(" ".join(m.group("k").lower().split()), int(m.group("n"))) for m in DEJAGNU.finditer(t)]
    if not found:
        return None
    passed = sum(n for k, n in found if k in ("expected passes", "expected failures"))
    return passed + sum(n for k, n in found if k not in ("expected passes", "expected failures")), passed


def _cargo(t: str) -> tuple[int, int] | None:
    found = re.findall(r"^test result: \w+\. (\d+) passed; (\d+) failed", t, re.MULTILINE)
    if not found:
        return None
    p, f = sum(int(a) for a, _ in found), sum(int(b) for _, b in found)
    return p + f, p


def _jest(t: str) -> tuple[int, int] | None:
    m = list(
        re.finditer(
            r"^Tests:\s+(?:(?P<f>\d+) failed, )?(?:\d+ skipped, )?(?:\d+ todo, )?(?:(?P<p>\d+) passed, )?"
            r"(?P<n>\d+) total",
            t,
            re.MULTILINE,
        )
    )
    return (_n(m[-1], "p") + _n(m[-1], "f"), _n(m[-1], "p")) if m else None


def _vitest(t: str) -> tuple[int, int] | None:
    m = re.findall(r"^\s*Tests\s+((?:\d+ (?:passed|failed|skipped|todo)(?: \| )?)+)\s*\(\d+\)\s*$", t, re.MULTILINE)
    if not m:
        return None
    said = {k: int(n) for n, k in re.findall(r"(\d+) (passed|failed|skipped|todo)", m[-1])}
    return said.get("passed", 0) + said.get("failed", 0), said.get("passed", 0)


def _maven(t: str) -> tuple[int, int] | None:
    found = re.findall(
        r"Results:\s*\n(?:.*\n){0,40}?.*Tests run: (\d+), Failures: (\d+), Errors: (\d+), "
        r"Skipped: (\d+)",
        t,
    )
    if not found:
        found = re.findall(r"Tests run: (\d+), Failures: (\d+), Errors: (\d+), Skipped: (\d+)\s*$", t, re.MULTILINE)[
            -1:
        ]
    if not found:
        return None
    ran = sum(int(n) - int(k) for n, _, _, k in found)
    return ran, ran - sum(int(f) + int(e) for _, f, e, _ in found)


def _tap(t: str) -> tuple[int, int] | None:
    p, f = re.findall(r"^# pass\s+(\d+)\s*$", t, re.MULTILINE), re.findall(r"^# fail\s+(\d+)\s*$", t, re.MULTILINE)
    if not p:
        return None
    return int(p[-1]) + int(f[-1] if f else 0), int(p[-1])


def _all(pattern: str, t: str) -> list[tuple[str, ...]]:
    return re.findall(pattern, t, re.MULTILINE)


def _lein(t: str) -> tuple[int, int] | None:
    m = _all(r"^Ran (\d+) tests? containing \d+ assertions?\.\s*\n(\d+) failures?, (\d+) errors?", t)
    return (int(m[-1][0]), max(0, int(m[-1][0]) - int(m[-1][1]) - int(m[-1][2]))) if m else None


def _julia(t: str) -> tuple[int, int] | None:
    head = list(re.finditer(r"^Test Summary:\s*\|([^\n]*)\n([^\n]*)", t, re.MULTILINE))
    if not head:
        return None
    cols = [c for c in head[-1][1].split() if c != "Time"]
    nums = [int(x) for x in head[-1][2].split("|", 1)[-1].split() if x.isdigit()]
    got = dict(zip(cols, nums)) if nums and len(nums) <= len(cols) else {}
    total = got.get("Total") or sum(v for k, v in got.items() if k in ("Pass", "Fail", "Error", "Broken"))
    return (total, got.get("Pass", 0)) if total else None


def _mix(t: str) -> tuple[int, int] | None:
    if not re.search(r"^Finished in [\d.]+ seconds", t, re.MULTILINE):
        return None
    m = _all(r"^(?:\d+ doctests?, )?(?:\d+ propert(?:y|ies), )?(\d+) tests?, (\d+) failures?", t)
    return (int(m[-1][0]), int(m[-1][0]) - int(m[-1][1])) if m else None


def _dotnet(t: str) -> tuple[int, int] | None:
    m = _all(r"^\s*(?:Passed|Failed)!\s+- Failed:\s+(\d+), Passed:\s+(\d+), Skipped:\s+\d+, Total:\s+\d+", t)
    return (sum(int(f) + int(p) for f, p in m), sum(int(p) for _, p in m)) if m else None


def _xctest(t: str) -> tuple[int, int] | None:
    m = _all(r"Executed (\d+) tests?, with (\d+) failures?", t)
    return (int(m[-1][0]), int(m[-1][0]) - int(m[-1][1])) if m else None


def _testthat(t: str) -> tuple[int, int] | None:
    m = _all(r"\[ FAIL (\d+) \| WARN \d+ \| SKIP \d+ \| PASS (\d+) \]", t)
    return (int(m[-1][0]) + int(m[-1][1]), int(m[-1][1])) if m else None


def _phpunit(t: str) -> tuple[int, int] | None:
    if m := _all(r"^OK \((\d+) tests?, \d+ assertions?\)", t):
        return int(m[-1]), int(m[-1])
    m = _all(r"^Tests: (\d+), Assertions: \d+(?:, Errors: (\d+))?(?:, Failures: (\d+))?", t)
    return (int(m[-1][0]), int(m[-1][0]) - int(m[-1][1] or 0) - int(m[-1][2] or 0)) if m else None


def _sbt(t: str) -> tuple[int, int] | None:
    m = _all(r"(?:Passed|Failed): Total (\d+), Failed (\d+), Errors (\d+)", t)
    return (sum(int(n) for n, _, _ in m), sum(int(n) - int(f) - int(e) for n, f, e in m)) if m else None


def _dart(t: str) -> tuple[int, int] | None:
    m = _all(r"\+(\d+)(?: ~\d+)?(?: -(\d+))?: (?:All tests passed!|Some tests failed\.)", t)
    return (int(m[-1][0]) + int(m[-1][1] or 0), int(m[-1][0])) if m else None


def _busted(t: str) -> tuple[int, int] | None:
    m = _all(r"^(\d+) successes? / (\d+) failures? / (\d+) errors?", t)
    return (sum(map(int, m[-1])), int(m[-1][0])) if m else None


def _scalatest(t: str) -> tuple[int, int] | None:
    m = _all(r"Tests: succeeded (\d+), failed (\d+), canceled (\d+)", t)
    return (sum(int(a) + int(b) + int(c) for a, b, c in m), sum(int(a) for a, _, _ in m)) if m else None


def _mocha(t: str) -> tuple[int, int] | None:
    runs = _all(r"^\s*(\d+) passing \([^)]*\)\s*\n(?:\s*\d+ pending\s*\n)?(?:\s*(\d+) failing)?", t)
    return (sum(int(p) + int(f or 0) for p, f in runs), sum(int(p) for p, _ in runs)) if runs else None


def _ounit(t: str) -> tuple[int, int] | None:
    runs = _all(
        r"^Ran: (\d+) tests? in: [\d.]+ seconds\.\s*\n(?:OK|FAILED: Cases: \d+ Tried: \d+ Errors: (\d+) "
        r"Failures: (\d+))",
        t,
    )
    return (
        (sum(int(n) for n, _, _ in runs), sum(int(n) - int(e or 0) - int(f or 0) for n, e, f in runs)) if runs else None
    )


def _alcotest(t: str) -> tuple[int, int] | None:
    runs = _all(r"^(?:Test Successful|(\d+) failures?!) in [\d.]+s\. (\d+) tests? run\.", t)
    return (sum(int(n) for _, n in runs), sum(int(n) - int(f or 0) for f, n in runs)) if runs else None


def _mtp(t: str) -> tuple[int, int] | None:
    m = _all(r"^\s*total: (\d+)\s*\n\s*failed: (\d+)\s*\n\s*succeeded: (\d+)", t)
    return (sum(int(n) for n, _, _ in m), sum(int(p) for _, _, p in m)) if m else None


def _ruby(t: str) -> tuple[int, int] | None:
    unit = _all(r"^(\d+) (?:tests|runs), \d+ assertions, (\d+) failures, (\d+) errors", t)
    if unit:
        return sum(int(n) for n, _, _ in unit), sum(int(n) - int(f) - int(e) for n, f, e in unit)
    spec = _all(r"^(\d+) examples?, (\d+) failures?", t)
    return (sum(int(n) for n, _ in spec), sum(int(n) - int(f) for n, f in spec)) if spec else None


READERS = (
    _pytest,
    _unittest,
    lambda t: _last(r"^\d+% tests passed, (?P<f>\d+) tests? failed out of (?P<n>\d+)", t, "n", "f"),
    _meson,
    _automake,
    _dejagnu,
    _cargo,
    _go,
    _maven,
    _jest,
    _vitest,
    _tap,
    _lein,
    _julia,
    _mix,
    _dotnet,
    _xctest,
    _testthat,
    _phpunit,
    _sbt,
    _dart,
    _busted,
    _scalatest,
    _mocha,
    _ounit,
    _alcotest,
    _mtp,
    _ruby,
)


def counted(log: Path) -> tuple[int, int] | None:
    t = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", _text(log)).replace("\r\n", "\n")
    for read in READERS:
        got = read(t)
        if got and got[0] > 0:
            return got
    return None


@dataclass(frozen=True)
class Outcome:
    """A test run as one layer read it. `report` names the layer: `junit`, each case from the report files; `summary`,
    the counts a structured stream or the runner's summary line gave; `suite`, the exit code alone, counting nothing."""

    report: Literal["junit", "summary", "suite"]
    total: int | None = None
    passed: int | None = None


def outcome(code: int | None, log: Path, cases: dict[str, str], counts: tuple[int, int] | None) -> Outcome | None:
    """The first layer that reads a test run, from its exit `code`, its `log`, the `cases` report files gave and the
    `counts` a structured stream gave: files, then counts, then the log's summary line, then the exit code. None only
    when the run was stopped and nothing counted it."""
    ran = [o for o in cases.values() if o != "skipped"]
    layers = (
        lambda: Outcome("junit", len(ran), ran.count("passed")) if ran else None,
        lambda: Outcome("summary", *counts) if counts else None,
        lambda: Outcome("summary", *got) if (got := counted(log)) else None,
        lambda: Outcome("suite") if code is not None else None,
    )
    return next((got for layer in layers if (got := layer())), None)


MISSING = (
    re.compile(r"(?m)(?:^|: )([\w.+-]+): (?:command )?not found$"),
    re.compile(r"(?m)^(?:/bin/)?(?:ba|z|da)?sh: (?:line \d+: )?([\w.+-]+): (?:command )?not found"),
    re.compile(r"exec: \"?([\w.+-]+)\"?: executable file not found"),
)
JDK = re.compile(r"(?i)invalid (?:target|source) release:? (?:1\.)?(\d+)|requires (?:Java|JDK) (\d+)")
JAVA = re.compile(r"Unable to locate a Java Runtime|JAVA_HOME is not (?:set|defined)")


def missing(log: Path) -> str | None:
    """The tool the log says is not installed here, as a person would name it ("java", "JDK 8"), or None."""
    t = _text(log)
    if m := JDK.search(t):
        return f"JDK {m.group(1) or m.group(2)}"
    if JAVA.search(t):
        return "java"
    for pattern in MISSING:
        if m := pattern.search(t):
            return m.group(1)
    return None


__all__ = ["READERS", "Outcome", "counted", "missing", "outcome"]
