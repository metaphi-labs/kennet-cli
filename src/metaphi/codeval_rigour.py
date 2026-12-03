"""Checks stronger than example tests, read from the tip in the profile's own pass over its files.

`read` answers one file's flag and counts, each only where its language has a table for it:

    fuzz            the file is a fuzz target as its language's tooling finds one, or sits in a `fuzz/` folder
    property_refs   property-based tests: a rule checked on generated inputs (proptest, QuickCheck, Hypothesis,
                    testing/quick, rapid, jqwik, fast-check and the like)
    proof_refs      proof harnesses and contracts a verifier checks (Kani, Verus, Prusti, Creusot, CBMC, ACSL, JML,
                    Gobra, Code Contracts, icontract, deal); these live in comments as often as in code

`checks` answers what the CI definitions and build files at the tip run beyond tests, as the schema's `Check` enums:
a race detector, sanitizers, Miri, Valgrind, a fuzz job, mutation testing, and `model` for a model checker or a
prover run over the code. Nothing here is named: a flag, a count or an enum.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from typing import Any

from metaphi import codebase_env
from metaphi.codeval_stores import _CPP, _JS, _JVM, FAMILY, strip


def _table(rows: Iterable[tuple[tuple[str, ...], str]]) -> dict[str, re.Pattern[str]]:
    return {k: re.compile(v, re.MULTILINE) for exts, v in rows for k in exts}


FUZZ_PATH = re.compile(r"(^|/)(fuzz|fuzzing|fuzzers|fuzz[_-]targets)/")
FUZZ = _table(
    (
        (("go",), r"^func Fuzz\w*\(\s*\w+\s+\*testing\.F\s*\)"),
        ((*_CPP, "swift"), r"\bLLVMFuzzerTestOneInput\b|\b__AFL_LOOP\(|\b__AFL_FUZZ_INIT\b|^[ \t]*FUZZ_TEST(?:_F)?\("),
        (("rs",), r"\bfuzz_target!|\bafl::fuzz!|\bbolero::check!"),
        (_JVM, r"\bfuzzerTestOneInput\b|^[ \t]*@FuzzTest\b"),
        (("py",), r"^[ \t]*(?:import|from)\s+atheris\b|\batheris\.(?:Setup|Fuzz)\("),
        (_JS, r"\bmodule\.exports\.fuzz\s*=|^export\s+(?:async\s+)?function\s+fuzz\("),
        (("cs",), r"\bFuzzer\.(?:Run|OutOfProcess\.Run|LibFuzzer\.Run)\("),
    )
)
PROPERTY = _table(
    (
        (("go",), r"\bquick\.Check(?:Equal)?\(|\brapid\.Check\(|\bgopter\.NewProperties\(|\bprop\.ForAll\("),
        (("rs",), r"\bproptest!|\bquickcheck!|#\[quickcheck\]|#\[proptest\]|\bprop_assert\w*!|\bprop_compose!"),
        (_CPP, r"\brc::check\(|\bRC_GTEST(?:_FIXTURE)?_PROP\("),
        (_JVM, r"^[ \t]*@Property\b|\bforAll\(|\bcheckAll\(|^[ \t]*@ForAll\b"),
        (("py",), r"^[ \t]*@(?:hypothesis\.)?given\(|\bRuleBasedStateMachine\b"),
        (_JS, r"\bfc\.(?:assert|property|asyncProperty)\(|\bjsc\.(?:property|forall)\("),
        (("cs",), r"\bProp\.ForAll\(|^[ \t]*\[Property\b"),
        (("ex", "exs"), r"\buse\s+(?:ExUnitProperties|PropCheck)\b|\bcheck\s+all\b"),
    )
)
PROOF = _table(
    (
        (
            ("rs",),
            r"#\[kani::proof|\bverus!\s*\{|#\[(?:requires|ensures|invariant|trusted|pure)\b|\bprusti_contracts\b",
        ),
        (
            _CPP,
            (
                r"\b__CPROVER_\w+|\b__VERIFIER_\w+"
                r"|(?:/\*@|//@)\s*(?:requires|ensures|assigns|loop\s+invariant|predicate|lemma|axiomatic)\b"
            ),
        ),
        (("go",), r"//\s*@\s*(?:requires|ensures|preserves|invariant|decreases)\b"),
        (_JVM, r"(?:/\*@|//@)\s*(?:requires|ensures|invariant|public\s+normal_behavior|loop_invariant)\b"),
        (("py",), r"^[ \t]*@(?:icontract\.)?(?:require|ensure|invariant)\(|^[ \t]*@deal\.(?:pre|post|ensure|inv)\b"),
        (("cs",), r"\bContract\.(?:Requires|Ensures|Invariant)\("),
    )
)


def read(path: str, body: bytes, row: dict[str, Any]) -> dict[str, Any]:
    """One tip file's flag and counts for its row. A vendored or generated file says nothing, and a language with no
    table is not measured, never 0."""
    ext, kind = row["ext"], row["kind"]
    if row.get("binary", True) or kind not in ("source", "test") or row.get("generated_header") or ext not in FAMILY:
        return {}
    text = body.decode("latin-1")
    code: list[str] = []

    def count(rx: re.Pattern[str]) -> int:
        if not rx.search(text):
            return 0
        if not code:
            code.append(strip(text, FAMILY[ext])[0])
        return len(rx.findall(code[0]))

    out: dict[str, Any] = {}
    if ext in FUZZ:
        out["fuzz"] = bool(FUZZ_PATH.search(path)) or bool(count(FUZZ[ext]))
    if ext in PROPERTY:
        out["property_refs"] = count(PROPERTY[ext])
    if ext in PROOF:
        out["proof_refs"] = len(PROOF[ext].findall(text))  # contracts are written in comments
    return out


BUILD_FILES = frozenset(
    (
        "makefile",
        "gnumakefile",
        "justfile",
        "taskfile.yml",
        "taskfile.yaml",
        "tox.ini",
        "noxfile.py",
        "cmakelists.txt",
        ".bazelrc",
        "meson.build",
        "build.gradle",
        "build.gradle.kts",
        "pom.xml",
        "package.json",
    )
)
_CARGO = r"\bcargo\s+(?:\+[\w.-]+\s+)?"
CHECKS = {
    "race": re.compile(
        r"(?<![\w-])-race\b|-fsanitize=[\w,-]*thread|\bTSAN_OPTIONS\b|-Z\s*sanitizer=thread|--cfg[= ]loom\b"
    ),
    "sanitizer": re.compile(
        r"-fsanitize=[\w,-]*(?:address|undefined|memory|leak)|\b(?:A|UB|M|L)SAN_OPTIONS\b"
        r"|-Z\s*sanitizer=(?:address|memory|leak)|(?<![\w-])-(?:asan|msan)\b"
    ),
    "miri": re.compile(_CARGO + r"miri\b"),
    "valgrind": re.compile(r"\bvalgrind\b"),
    "fuzz": re.compile(
        _CARGO + r"fuzz\b|(?<![\w-])-fuzz(?:time)?[= ]|-fsanitize=[\w,-]*fuzzer|\bafl-fuzz\b|\bhonggfuzz\b"
        r"|\bgoogle/(?:oss-fuzz|clusterfuzzlite)\b|\bcifuzz\b|\bjazzer\b|\batheris\b"
    ),
    "mutation": re.compile(
        _CARGO + r"mutants\b|\bmutmut\b|\bpitest\b|\bstryker\b|\bgo-mutesting\b|\bgremlins\s+unleash\b|\bmull-runner\b"
    ),
    "model": re.compile(
        _CARGO + r"kani\b|\btla2tools\b|\btlc\b|\bapalache-mc\b|\bcbmc\b|\bframa-c\b|\bverus\b"
        r"|\bdafny\s+(?:verify|build)\b"
        r"|\blake\s+build\b|\bcoqc\b|\bisabelle\s+build\b|\bfstar(?:\.exe)?\b|\bgobra\b|\bcargo-prusti\b|\bcreusot\b"
    ),
}


def checks(paths: Iterable[str], read: Callable[[str], bytes | None]) -> list[str]:
    """What the CI definitions and build files at the tip run beyond tests, in the schema's order."""
    found: set[str] = set()
    for p in sorted(paths):
        ci = any(pattern.search(p) for _n, pattern in codebase_env.CI)
        if not ci and (os.path.basename(p).lower() not in BUILD_FILES or codebase_env.VENDORED.search(p)):
            continue
        body = read(p)
        if body is None:
            continue
        text = body.decode("latin-1")
        found.update(name for name, rx in CHECKS.items() if name not in found and rx.search(text))
    return [name for name in CHECKS if name in found]
