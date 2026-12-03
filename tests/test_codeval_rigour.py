from __future__ import annotations

from metaphi import codeval, codeval_rigour


def row(path: str, text: str) -> dict:
    r = {"ext": codeval._ext(path), "kind": codeval._kind(path), "binary": False, "generated_header": False}
    return codeval_rigour.read(path, text.encode(), r)


def test_a_fuzz_target_is_found_by_its_language_and_by_its_folder_and_never_by_a_comment():
    assert row("parse_test.go", "package p\nfunc FuzzParse(f *testing.F) {\n}\n")["fuzz"] is True
    assert row("fuzz/fuzz_targets/decode.rs", "fn main() {}\n")["fuzz"] is True
    assert row("src/dec.c", "int LLVMFuzzerTestOneInput(const uint8_t *d, size_t n) { return 0; }\n")["fuzz"] is True
    assert row("parse.go", "package p\n// func FuzzParse(f *testing.F) is planned\nfunc Parse() {}\n")["fuzz"] is False


def test_property_tests_and_proof_contracts_are_counted_where_the_language_has_a_table():
    rust = "proptest! {\n  #[test]\n  fn round(x in any::<u8>()) { prop_assert_eq!(dec(enc(x)), x); }\n}\n"
    assert row("tests/round.rs", rust)["property_refs"] == 2
    py = "from hypothesis import given\n@given(st.binary())\ndef test_round(b):\n    assert dec(enc(b)) == b\n"
    assert row("tests/test_round.py", py)["property_refs"] == 1
    c = "/*@ requires n >= 0;\n    ensures \\result >= 0; */\nint f(int n) { __CPROVER_assume(n < 9); return n; }\n"
    assert row("src/f.c", c)["proof_refs"] == 2
    assert row("src/k.rs", "#[kani::proof]\nfn check() {}\n")["proof_refs"] == 1
    plain = row("main.go", "package main\nfunc main() {}\n")
    assert plain == {"fuzz": False, "property_refs": 0, "proof_refs": 0}
    assert row("README.md", "proptest!") == {} and row("lib.swift", "let x = 1\n") == {"fuzz": False}


def test_checks_are_read_from_ci_and_build_files_only():
    files = {
        ".github/workflows/ci.yml": "jobs:\n  t:\n    steps:\n      - run: go test -race ./...\n"
        "      - run: cargo +nightly miri test\n",
        "Makefile": "fuzz:\n\tgo test -fuzz=FuzzParse -fuzztime=30s ./parse\n"
        "san:\n\tcc -fsanitize=address,undefined x.c\n",
        "docs/notes.md": "we should run valgrind and cargo mutants one day\n",
        "vendor/lib/Makefile": "check:\n\tvalgrind ./t\n",
    }
    assert codeval_rigour.checks(files, lambda p: files[p].encode()) == ["race", "sanitizer", "miri", "fuzz"]
    assert codeval_rigour.checks({"main.go": ""}, lambda p: b"") == []
