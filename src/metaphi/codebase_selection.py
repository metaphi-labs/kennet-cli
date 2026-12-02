"""Running only a commit's own test files, where its test framework can be told which.

A past commit's sides run the test files the commit changed (fail-to-pass); the tip runs the whole suite once. Each
framework in `FRAMEWORKS` says how it is called, which of the changed files it can select, and how they are passed.
A command no framework here can narrow runs whole."""

from __future__ import annotations

import posixpath
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

END = re.compile(r"&&|\|\||[;|)]|$")
CD = re.compile(r"(?:^|[\s;&|(])(?:cd|pushd)\s")


def _stems(files: list[str]) -> list[str]:
    return sorted({posixpath.splitext(posixpath.basename(f))[0] for f in files})


@dataclass(frozen=True)
class Framework:
    call: re.Pattern  # the framework's invocation, up to the point its arguments start
    files: re.Pattern  # the changed files it can select
    args: Callable[[list[str]], list[str]]  # the selected files as its arguments


def _framework(call: str, files: str, args: Callable[[list[str]], list[str]]) -> Framework:
    return Framework(re.compile(rf"(?<![\w./-]){call}(?=[\s;&|)]|$)"), re.compile(files), args)


FRAMEWORKS = (
    _framework(r"(?:python3? -m )?pytest", r"(?:^|/)(?:test_[^/]*|[^/]*_test)\.py$", lambda fs: fs),
    _framework(r"go test", r"_test\.go$", lambda fs: sorted({"./" + (posixpath.dirname(f) or ".") for f in fs})),
    _framework(
        r"cargo (?:\+\S+ )?test", r"^tests/[^/]+\.rs$", lambda fs: [a for s in _stems(fs) for a in ("--test", s)]
    ),
    _framework(
        r"(?:npx )?(?:jest|vitest(?: run)?)", r"(?:\.(?:test|spec)\.[cm]?[jt]sx?|/__tests__/[^/]+)$", lambda fs: fs
    ),
    _framework(
        r"(?:\./)?mvnw?\s[^;&|]*?\btest",
        r"(?:Test|Tests|IT)\.(?:java|kt)$",
        lambda fs: ["-Dtest=" + ",".join(_stems(fs)), "-Dsurefire.failIfNoSpecifiedTests=false"],
    ),
    _framework(
        r"(?:sh )?(?:\./)?gradlew?\s[^;&|]*?\btest",
        r"(?:Test|Tests)\.(?:java|kt)$",
        lambda fs: [a for s in _stems(fs) for a in ("--tests", f"*{s}")],
    ),
    _framework(
        r"dotnet test",
        r"Tests?\.(?:cs|fs)$",
        lambda fs: ["--filter", "|".join(f"FullyQualifiedName~{s}" for s in _stems(fs))],
    ),
)


def _named(token: str, src: Path) -> bool:
    """Whether a raw argument names what to run (a path or package pattern), rather than an option or its value."""
    if token.startswith("-") or "=" in token or "$" in token:
        return False
    bare = token.strip("'\"")
    return "/" in bare or bare.endswith((".py", ".go", ".rs", ".js", ".ts")) or (src / bare).is_dir()


def _runnable(path: str) -> bool:
    """A changed test file that holds tests, rather than a helper or fixture beside them."""
    return any(fw.files.search(path) for fw in FRAMEWORKS)


def _words(command: str) -> list[str] | None:
    try:
        return shlex.split(command)
    except ValueError:
        return None


def narrowed(command: str, files: list[str], src: Path) -> str | None:
    """`command` running only `files`, the commit's changed test files, by the last framework call in it that can
    select them all; the names it gave of what to run are replaced. None where none can: it runs whole."""
    words = _words(command)
    if words and words[:2] == ["bash", "-ec"] and len(words) == 3:
        inner = narrowed(words[2], files, src)
        return None if inner is None else f"bash -ec {shlex.quote(inner)}"
    for fw in FRAMEWORKS:
        calls = list(fw.call.finditer(command))
        chosen = [f for f in files if fw.files.search(f)]
        if not calls or not chosen or len(chosen) != len([f for f in files if _runnable(f)]):
            continue
        at = calls[-1].end()
        if CD.search(command[:at]):  # run from another directory: the files' paths would not hold there
            return None
        end = END.search(command, at).start()
        kept = [t for t in command[at:end].split() if not _named(t, src)]
        given = " ".join([*map(shlex.quote, fw.args(chosen)), *kept])
        return f"{command[:at]} {given}{' ' if end < len(command) else ''}{command[end:]}"
    return None


__all__ = ["FRAMEWORKS", "narrowed"]
