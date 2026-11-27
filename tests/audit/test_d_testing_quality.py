"""Audit D: how good are the tests themselves. Constructed data only, home=/home/user."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from support import CASES, FIX, TESTS, convert_case, golden_text
from wadachi.convert import REGISTRY, base

ROOT = TESTS.parent
CONVERTERS = {n: c for n, c in REGISTRY.items()}


# ---- D1: can the `measured` claim be reproduced from the repo? -------------

def _machine_evidence(version: str) -> list[str]:
    """Non-prose artifacts (not *.md, src/, fixtures or conformance files that echo an invented
    version) that name a measured version: a manifest, script or CI step."""
    hits = []
    for base_dir in (ROOT / "tests", ROOT / ".github", ROOT / "scripts"):
        if not base_dir.exists():
            continue
        for p in base_dir.rglob("*"):
            # tests/*.py and fixtures only echo a version the fixture itself invented (see below).
            if p.is_file() and p.suffix in (".json", ".yml", ".yaml", ".toml", ".sh", ".txt") \
                    and "audit" not in p.parts and "fixtures" not in p.parts:
                try:
                    if version in p.read_text(encoding="utf-8"):
                        hits.append(str(p.relative_to(ROOT)))
                except UnicodeDecodeError:
                    pass
    return hits


@pytest.mark.parametrize("harness", sorted(REGISTRY))
@pytest.mark.xfail(strict=True, reason="D1: no manifest, script or CI step reproduces CONVERTER['measured']; "
                                       "the claim rests on prose in adapters/*.md")
def test_d1_every_measured_version_has_a_reproducible_artifact(harness):
    measured = REGISTRY[harness].CONVERTER.get("measured", [])
    assert measured
    missing = [v for v in measured if not _machine_evidence(v)]
    assert not missing, f"{harness}: no artifact reproduces {missing}"


def test_d1_goldens_copy_measured_from_src_and_fixtures_are_not_from_a_measured_version():
    # The goldens contain CONVERTER['measured'] only because the converter wrote it there.
    # The constructed fixtures' own harness.version is 9.8.7, which is in no measured list, so no
    # fixture even claims to be from a measured version.
    for name in ("claude-code/parent", "claude-code/child"):
        header = convert_case(name)[0]
        assert header["harness"]["version"] == "9.8.7"
        assert header["harness"]["version"] not in header["converter"]["measured"]


def test_d1_opencode_measurement_names_an_older_converter_than_the_one_shipped():
    # adapters/opencode.md: "Converter 0.1.3 converted all 145 discovered sessions".
    text = (ROOT / "adapters" / "opencode.md").read_text()
    assert "Converter 0.1.3 converted all 145" in text
    assert REGISTRY["opencode"].CONVERTER["version"] != "0.1.3"  # measured list is not for 0.2.0 re-run


# ---- D2: goldens and what the assertions check -----------------------------

@pytest.mark.parametrize("name", sorted(CASES))
def test_d2_goldens_equal_converter_output(name):
    # Pin: each golden is byte-equal to what the converter under test produces now.
    got = golden_text(name, convert_case(name))
    assert got == CASES[name][2].read_text(encoding="utf-8")


def test_d2_goldens_were_regenerated_by_the_converter_not_written_first():
    # git history: every commit that touched a golden also touched the converter in the same commit.
    # A golden updated in lock-step with src/ is a snapshot, not an independent oracle.
    log = subprocess.run(
        ["git", "log", "--format=%h", "--", "tests/fixtures/claude-code/parent.expected.jsonl",
         "tests/fixtures/codex/goal-continuation.expected.jsonl", "tests/fixtures/grok/expected.jsonl",
         "tests/fixtures/antigravity/expected.jsonl"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    if not log:
        pytest.skip("no git history")
    lockstep = 0
    for c in log:
        files = subprocess.run(["git", "show", "--name-only", "--format=", c], cwd=ROOT,
                               capture_output=True, text=True).stdout
        lockstep += "src/wadachi/convert/" in files
    assert lockstep == len(log), "some golden changed without a converter change"


def test_d2_opencode_has_no_golden_and_no_fixture_directory():
    assert not list(FIX.glob("opencode*"))


def test_d2_codex_and_opencode_tests_swap_in_a_fake_converter_name():
    # The semantic tests for these converters run under a patched CONVERTER, so they never
    # exercise the real CONVERTER dict that goes into the header.
    for f in ("test_codex.py", "test_opencode.py"):
        assert "monkeypatch.setattr(" in (TESTS / f).read_text() and "CONVERTER" in (TESTS / f).read_text()


@pytest.mark.parametrize("name", sorted(CASES))
def test_d2_meaning_not_just_bytes(name):
    """Independent meaning check, derived from the *input*, not from the golden."""
    lines = convert_case(name)
    events = lines[1:]
    ids = {e["id"] for e in events}
    seqs = [e["seq"] for e in events]
    assert seqs == list(range(len(events)))
    turns = [e["turn"] for e in events]
    assert turns == sorted(turns)
    # a turn begins exactly at a prompt
    prompts = [e for e in events if e["type"] == "prompt"]
    assert [p["turn"] for p in prompts] == list(range(1, len(prompts) + 1))
    # `of` points backwards to an existing event
    pos = {e["id"]: e["seq"] for e in events}
    for e in events:
        if "of" in e:
            assert e["of"] in ids and pos[e["of"]] < e["seq"]
    # tool_result is actor tool and links to a tool_call where it links at all
    kinds = {e["id"]: e["type"] for e in events}
    for e in events:
        if e["type"] == "tool_result":
            assert e["actor"] == "tool"
            if "of" in e:
                assert kinds[e["of"]] == "tool_call"
        if e["type"] == "prompt":
            assert e["actor"] in ("human", "caller", "harness") or e["how"]


# ---- D3: determinism -------------------------------------------------------

SCRIPT = Path(__file__).with_name("support.py")


def _digest(extra: dict) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONHASHSEED", "TZ", "LC_ALL", "LANG")}
    env.update(extra)
    out = subprocess.run([sys.executable, str(SCRIPT)], env=env, capture_output=True, text=True, cwd=ROOT)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_d3_conversion_is_byte_identical_across_hashseed_tz_and_locale():
    ref = _digest({"PYTHONHASHSEED": "0", "TZ": "UTC", "LC_ALL": "C.UTF-8"})
    assert set(ref) == set(CASES) | {"opencode"}
    for extra in ({"PYTHONHASHSEED": "1"}, {"PYTHONHASHSEED": "random"}, {"TZ": "Pacific/Chatham"},
                  {"LC_ALL": "C"}, {"LC_ALL": "C", "TZ": "Pacific/Chatham", "PYTHONHASHSEED": "99"},
                  {"PYTHONUTF8": "0", "LC_ALL": "C"}):
        assert _digest(extra) == ref, extra


def test_d2_codex_golden_was_written_under_a_fake_converter_header():
    # The shipped codex CONVERTER never appears in any golden, so E1-style pinning has nothing to hold.
    real = convert_case("codex/goal", real_codex=True)[0]["converter"]
    committed = json.loads((FIX / "codex" / "goal-continuation.expected.jsonl").read_text().splitlines()[0])["converter"]
    assert committed == {"name": "constructed-codex-fixture", "version": "9.8.7"}
    assert real["name"] == "wadachi-codex" and real != committed


def test_d3_twice_in_one_process_is_identical():
    for n in CASES:
        assert golden_text(n, convert_case(n)) == golden_text(n, convert_case(n))


# ---- D4: coverage of mapped record types -----------------------------------

def _fixture_only_coverage(tmp_path_factory) -> dict[str, float]:
    """Branch coverage of each converter when ONLY the committed fixtures are converted."""
    d = tmp_path_factory.mktemp("cov")
    script = d / "fx.py"
    script.write_text("import sys; sys.path.insert(0, %r)\nimport support\n"
                      "[support.convert_case(n) for n in support.CASES]\n" % str(Path(__file__).parent))
    env = {**os.environ, "COVERAGE_FILE": str(d / ".cov")}
    run = subprocess.run([sys.executable, "-m", "coverage", "run", "--branch", "--source=wadachi.convert", str(script)],
                         env=env, capture_output=True, text=True, cwd=ROOT)
    if run.returncode:
        pytest.skip("coverage is not installed")
    subprocess.run([sys.executable, "-m", "coverage", "json", "-o", str(d / "c.json")], env=env, cwd=ROOT,
                   capture_output=True, check=True)
    files = json.loads((d / "c.json").read_text())["files"]
    return {Path(k).stem: v["summary"]["percent_covered"] for k, v in files.items()}


@pytest.fixture(scope="module")
def fixture_cov(tmp_path_factory):
    return _fixture_only_coverage(tmp_path_factory)


@pytest.mark.parametrize("module", ["claude_code", "codex", "grok", "antigravity", "opencode"])
@pytest.mark.xfail(strict=True, reason="D4: fixture-only branch coverage of the converter is under 90% "
                                       "(measured: claude_code ~78, codex ~61, grok ~83, antigravity ~85, opencode ~10)")
def test_d4_fixtures_alone_exercise_most_of_each_converter(fixture_cov, module):
    assert fixture_cov[module] >= 90, fixture_cov[module]


# Record kinds each converter maps (string literals in its dispatch) that appear in no committed fixture.
UNEXERCISED = {
    "claude_code.py": ["Bash", "Task", "compact_boundary", "redacted_thinking"],
    "codex.py": ["compacted", "turn_context", "world_state", "function_call", "function_call_output",
                 "token_count", "McpToolCall", "FileChange", "ContextCompaction", "ImageView", "web.search",
                 "turn_aborted"],
    "antigravity.py": ["manage_task", "read_url_content"],
}
FIXTURE_FILES = {
    "claude_code.py": ["claude-code"], "codex.py": ["codex"], "antigravity.py": ["antigravity"],
}


@pytest.mark.parametrize("module", sorted(UNEXERCISED))
def test_d4_pin_mapped_but_unexercised_record_types(module):
    src = (ROOT / "src" / "wadachi" / "convert" / module).read_text()
    fixtures = ""
    for d in FIXTURE_FILES[module]:
        for p in (FIX / d).rglob("*"):
            if p.is_file() and "expected" not in p.name and p.suffix in (".json", ".jsonl"):
                fixtures += p.read_text()
    for literal in UNEXERCISED[module]:
        assert f'"{literal}"' in src, f"{literal} no longer mapped: update the pin"
        assert f'"{literal}"' not in fixtures, f"{literal} is now in a fixture: drop it from the pin"


def test_d4_opencode_has_no_committed_fixture_so_it_is_only_tested_through_inline_sqlite():
    assert not list(FIX.glob("opencode*"))


# ---- D5: malformed input must fail with a named error, never crash ---------

from wadachi.validate import validate_path  # noqa: E402

HUGE = b'{"a":"' + b"x" * (8 * 1024 * 1024) + b'"}\n'

MALFORMED = {
    "truncated-json": b'{"type":"session","format":"wadachi/0.1"',
    "truncated-after-lf": b'{"type":"sess',
    "lone-surrogate-escape": b'{"type":"session","a":"\\ud800"}\n',
    "lone-surrogate-raw-utf8": b'{"a":"\xed\xa0\x80"}\n',
    "big-int": b'{"type":"session","n":9007199254740993}\n',
    "big-float": b'{"type":"session","n":1e400}\n',
    "huge-line": HUGE,
    "empty": b"",
    "only-lf": b"\n\n\n",
    "nul-bytes": b"\x00" * 100 + b"\n",
    "bom": b'\xef\xbb\xbf{"type":"session"}\n',
    "crlf": b'{"type":"session"}\r\n',
    "nan": b'{"n":NaN}\n',
    "dup-keys": b'{"type":"session","type":"x"}\n',
    "deep": b"[" * 100000 + b"]" * 100000 + b"\n",
}


@pytest.mark.parametrize("name", sorted(MALFORMED))
def test_d5_validator_names_a_problem_never_raises(tmp_path, name):
    f = tmp_path / "x.jsonl"
    f.write_bytes(MALFORMED[name])
    problems = validate_path(f)  # must not raise
    assert isinstance(problems, list) and problems
    assert all(p.code for p in problems)


DEEP = pytest.mark.xfail(strict=True, reason="D5: RecursionError is not a named input error (json.loads, 100k-deep array)")


@pytest.mark.parametrize("name", [pytest.param(n, marks=DEEP) if n == "deep" else n for n in sorted(MALFORMED)])
@pytest.mark.parametrize("harness", ["claude-code", "codex", "grok", "antigravity"])
def test_d5_jsonl_converters_fail_with_named_error(tmp_path, name, harness):
    from wadachi.convert import REGISTRY
    mod = REGISTRY[harness]
    f = tmp_path / "x.jsonl"
    f.write_bytes(MALFORMED[name])
    try:
        inp = next(iter(base.sessions(mod, [f])))
        lines = base.convert(mod, inp)
    except (ValueError, OSError, KeyError, TypeError, StopIteration) as err:
        # dump.INPUT_ERRORS catches these; message must be non-empty so the user sees *something*
        assert str(err) or isinstance(err, StopIteration)
        return
    except RecursionError:
        pytest.fail("RecursionError escapes dump.INPUT_ERRORS")
    assert isinstance(lines, list)


@pytest.mark.xfail(strict=True, reason="D5: RecursionError from json.loads is not in dump.INPUT_ERRORS; "
                                       "one deeply nested line crashes the whole dump with a traceback")
def test_d5_recursion_error_escapes_dump(tmp_path, monkeypatch):
    """100k-deep JSON in a session file: json.loads raises RecursionError, which is not in
    dump.INPUT_ERRORS, so `wadachi dump` crashes with a traceback instead of counting failed=1."""
    from wadachi import dump as dumping
    from wadachi.convert import claude_code as cc
    home = tmp_path / "home"
    (home / "projects" / "p").mkdir(parents=True)
    (home / "projects" / "p" / "s.jsonl").write_bytes(MALFORMED["deep"])
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    try:
        rc = dumping.dump(tmp_path / "store", harness="claude-code")
    except RecursionError:
        pytest.fail("D5: RecursionError crashed dump")
    assert rc == 1
