"""Audit E: versioning and pinning. Constructed data only, home=/home/user."""

import hashlib
import json
import re
import shutil
import subprocess
import sys
import venv
from pathlib import Path

import pytest

import wadachi
from support import CASES, TESTS, real_digests
from wadachi import dump as dumping
from wadachi.canonical import dumps, ecmascript_number
from wadachi.convert import REGISTRY, base, claude_code
from wadachi.validate import validate_path, validate_store

ROOT = TESTS.parent
TABLE = Path(__file__).with_name("golden_versions.json")


# ---- E1: converter output must not change under the same converter version --

def _keyed(digests: dict[str, str]) -> dict[str, str]:
    out = {}
    for name, h in digests.items():
        c = CASES[name][0].CONVERTER
        out[f'{c["name"]}@{c["version"]}/{name}'] = h
    return out


def test_e1_golden_output_matches_the_committed_version_table():
    """Fails if a converter's output changes while CONVERTER['version'] does not: the key
    name@version would map to a different hash. Bump the version, then add a new row."""
    table = json.loads(TABLE.read_text())
    assert _keyed(real_digests()) == table


def test_e1_the_table_catches_an_unversioned_behaviour_change(monkeypatch):
    # Simulate a converter edit that forgets to bump the version, with the golden regenerated.
    table = json.loads(TABLE.read_text())
    monkeypatch.setitem(claude_code.KINDS, "WebFetch", "other")
    changed = _keyed(real_digests())
    assert claude_code.CONVERTER["version"] == "0.4.1"
    assert changed != table
    assert [k for k in table if changed[k] != table[k]] == [
        "wadachi-claude-code@0.4.1/claude-code/child", "wadachi-claude-code@0.4.1/claude-code/parent"]


def test_e1_table_rows_are_append_only_against_origin_main():
    r = subprocess.run(["git", "show", "origin/main:tests/audit/golden_versions.json"], cwd=ROOT,
                       capture_output=True, text=True)
    if r.returncode:
        pytest.skip("table not on origin/main yet")
    old = json.loads(r.stdout)
    new = json.loads(TABLE.read_text())
    assert all(new.get(k) == v for k, v in old.items()), "a released version's golden hash was edited in place"


def test_e1_existing_suite_does_not_notice_a_regenerated_golden(monkeypatch, tmp_path):
    """Why the table is needed: with src changed and the golden regenerated, the existing golden
    test passes, because it compares only converter output to a file the converter produced."""
    from test_claude_code import golden, convert, PARENT
    monkeypatch.setitem(claude_code.KINDS, "WebFetch", "other")
    regenerated = golden(convert(PARENT))
    assert regenerated != (CASES["claude-code/parent"][2]).read_text()  # differs from the committed golden...
    assert golden(convert(PARENT)) == regenerated  # ...but a regenerated one self-agrees, version unchanged.


def test_e1_package_version_is_0_1_0_and_converters_are_further_along():
    assert wadachi.__version__ == "0.1.0"
    assert re.search(r'^version = "0\.1\.0"', (ROOT / "pyproject.toml").read_text(), re.M)
    versions = {n: c.CONVERTER["version"] for n, c in REGISTRY.items()}
    assert min(v.split(".")[1] for v in versions.values()) == "2"  # converters at 0.2-0.4
    assert wadachi.FORMAT == "wadachi/0.1"


@pytest.mark.xfail(strict=True, reason="E1: the repository has no git tags, so no installed commit is a named release")
def test_e1_there_is_a_release_tag():
    tags = subprocess.run(["git", "tag", "--list"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    assert tags


@pytest.mark.xfail(strict=True, reason="E1: README installs the moving default branch (no @tag or @sha)")
def test_e1_readme_install_is_pinned():
    m = re.search(r"pip install (git\+https://\S+)", (ROOT / "README.md").read_text())
    assert m and re.search(r"@[0-9a-f]{7,40}$|@v?\d+\.\d+", m.group(1)), m.group(1)


# ---- E2: dependencies and canonical output ----------------------------------

@pytest.mark.xfail(strict=True, reason="E2: CI actions are pinned by mutable tag, not commit SHA")
def test_e2_ci_actions_are_pinned_by_sha():
    uses = re.findall(r"uses:\s*(\S+)", (ROOT / ".github/workflows/ci.yml").read_text())
    assert uses and all(re.search(r"@[0-9a-f]{40}$", u) for u in uses), uses


@pytest.mark.xfail(strict=True, reason="E2: dependencies are '>=' only and there is no lock or constraints file")
def test_e2_dependencies_are_bounded_or_locked():
    text = (ROOT / "pyproject.toml").read_text()
    deps = re.findall(r'"((?:jsonschema|zstandard|pytest)[^"]*)"', text)
    locked = any((ROOT / n).exists() for n in ("uv.lock", "poetry.lock", "requirements.lock", "constraints.txt",
                                               "requirements.txt", "pdm.lock"))
    assert locked or all("<" in d or "==" in d for d in deps), deps


@pytest.mark.xfail(strict=True, reason="E2: CI installs '.[test]' without the zstd extra; no test touches .jsonl.zst")
def test_e2_zstd_path_is_exercised_by_ci_and_tests():
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    tests = "".join(p.read_text() for p in TESTS.glob("test_*.py"))
    assert "zstd" in ci and ".zst" in tests


def test_e2_canonical_module_does_not_use_jsonschema():
    # Canonical bytes come from wadachi.canonical alone; jsonschema only judges them.
    for mod in ("canonical", "escape", "ids", "times"):
        assert "jsonschema" not in (ROOT / "src" / "wadachi" / f"{mod}.py").read_text()


# Number.prototype.toString outputs, written from ECMA-262 / RFC 8785 section 3.2.2.3 by hand.
ES_VECTORS = [
    (0.0, "0"), (-0.0, "0"), (1.0, "1"), (-1.5, "-1.5"), (0.1, "0.1"), (1e21, "1e+21"), (1e20, "100000000000000000000"),
    (123456789012345680000.0, "123456789012345680000"), (1e-6, "0.000001"), (1e-7, "1e-7"), (5e-324, "5e-324"),
    (1.7976931348623157e308, "1.7976931348623157e+308"), (4.35, "4.35"), (0.30000000000000004, "0.30000000000000004"),
    (2.5e-5, "0.000025"), (1.5e-7, "1.5e-7"), (9007199254740991.0, "9007199254740991"), (1e300, "1e+300"),
    (333333333.33333329, "333333333.3333333"),
]


@pytest.mark.parametrize("value,expected", ES_VECTORS)
def test_e2_float_formatting_matches_ecmascript(value, expected):
    # repr() is the shortest round-trip string on every CPython >= 3.1, so CI's 3.10-3.13 agree.
    assert ecmascript_number(value) == expected


def test_e2_integer_valued_floats_and_ints_serialise_alike():
    assert dumps({"a": 1.0, "b": 1, "c": 1e3}) == dumps({"a": 1, "b": 1, "c": 1000})


def test_e2_validator_verdicts_agree_between_jsonschema_floor_and_current(tmp_path):
    """Install the declared floor (jsonschema 4.18.0) beside the current one and compare every
    problem (code, line, message) on all conformance files. Skipped when pip cannot reach an index."""
    env = tmp_path / "floor"
    venv.create(env, with_pip=True, clear=True)
    py = env / "bin" / "python"
    pip = subprocess.run([str(py), "-m", "pip", "install", "-q", "jsonschema==4.18.0"], capture_output=True, text=True)
    if pip.returncode:
        pytest.skip("cannot install the jsonschema floor offline")
    script = tmp_path / "v.py"
    script.write_text(
        "import sys, json\nsys.path.insert(0, %r)\nfrom pathlib import Path\nfrom wadachi.validate import validate_path\n"
        "root = Path(%r)\nout = {}\n"
        "for p in sorted(list((root/'conformance').rglob('*.jsonl')) + [root/'conformance/valid/store', root/'examples/store']):\n"
        "    out[str(p)] = sorted((x.code, x.line, x.message) for x in validate_path(p))\nprint(json.dumps(out, sort_keys=True))\n"
        % (str(ROOT / "src"), str(ROOT)))
    floor = subprocess.run([str(py), str(script)], capture_output=True, text=True)
    assert floor.returncode == 0, floor.stderr
    cur = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
    assert json.loads(floor.stdout) == json.loads(cur.stdout)


# ---- E3: what 'unmeasured' amounts to ---------------------------------------

class Toy:
    HARNESS = "toy"
    SOURCE_FORMAT = "toy-jsonl"
    KINDS = {}

    def __init__(self, paths, measured):
        self.paths = paths
        self.CONVERTER = {"name": "toy-converter", "version": "1.0.0", "measured": measured}

    def native_id(self, records):
        return "toy-1"

    def discover(self):
        for p in self.paths:
            yield base.DiscoveredSession("toy-1", p, p.stat().st_size)

    def session_header(self):
        return {"harness": {"name": "toy", **({"version": self.version} if self.version is not None else {})}}

    def map_record(self, position, rec):
        return [{"pos": str(position), "type": "prompt", "actor": "human", "data": {"text": "Invented."}}]

    def prepare(self, records):
        return self


def _run_toy(tmp_path, monkeypatch, capsys, version, measured):
    src = tmp_path / "t.jsonl"
    src.write_text('{"x":1}\n')
    toy = Toy([src], measured)
    toy.version = version
    for name in list(REGISTRY):
        monkeypatch.delitem(REGISTRY, name)
    monkeypatch.setitem(REGISTRY, "toy", toy)
    store = tmp_path / "store"
    rc = dumping.dump(store)
    return rc, capsys.readouterr().out.strip(), store


@pytest.mark.parametrize("version,measured,word", [
    (None, ["1.0"], "unversioned=1"),
    ("", ["1.0"], "unmeasured=1"),
    ("dev", ["1.0"], "unmeasured=1"),
    ("1.0", ["1.0"], None),
    ("1.0 ", ["1.0"], "unmeasured=1"),
    ("v1.0", ["1.0"], "unmeasured=1"),
    ("1.0", [], "unmeasured=1"),   # the converter template's empty list: everything is unmeasured
])
def test_e3_version_classes(tmp_path, monkeypatch, capsys, version, measured, word):
    rc, out, store = _run_toy(tmp_path, monkeypatch, capsys, version, measured)
    assert rc == 0
    if word is None:
        assert out == "toy: converted=1 skipped=0 failed=0"
    else:
        assert out == f"toy: converted=1 skipped=0 failed=0 {word}"
    assert validate_store(store) == []


def test_e3_converter_without_measured_is_never_reported(tmp_path, monkeypatch, capsys):
    src = tmp_path / "t.jsonl"
    src.write_text('{"x":1}\n')
    toy = Toy([src], None)
    toy.CONVERTER.pop("measured")
    toy.version = "anything"
    for name in list(REGISTRY):
        monkeypatch.delitem(REGISTRY, name)
    monkeypatch.setitem(REGISTRY, "toy", toy)
    assert dumping.dump(tmp_path / "store") == 0
    assert capsys.readouterr().out.strip() == "toy: converted=1 skipped=0 failed=0"


@pytest.mark.xfail(strict=True, reason="E3: 'unmeasured' is only a count printed by dump with exit 0: "
                                       "no session id is named and nothing in the store flags the session")
def test_e3_unmeasured_sessions_are_named_or_fail_the_run(tmp_path, monkeypatch, capsys):
    rc, out, store = _run_toy(tmp_path, monkeypatch, capsys, "dev", ["1.0"])
    sid = next((store / "sessions").glob("*.jsonl")).stem
    assert rc != 0 or sid in out


def test_e3_validate_does_not_report_unmeasured_sessions(tmp_path, monkeypatch, capsys):
    rc, out, store = _run_toy(tmp_path, monkeypatch, capsys, "dev", ["1.0"])
    session = next((store / "sessions").glob("*.jsonl"))
    header = json.loads(session.read_text().splitlines()[0])
    assert header["harness"]["version"] not in header["converter"]["measured"]
    assert validate_path(session) == []  # SPEC says tools SHOULD report; the validator is silent


def test_e3_second_dump_skips_but_still_counts_unmeasured(tmp_path, monkeypatch, capsys):
    rc, out, store = _run_toy(tmp_path, monkeypatch, capsys, "dev", ["1.0"])
    assert dumping.dump(store) == 0
    assert capsys.readouterr().out.strip() == "toy: converted=0 skipped=1 failed=0 unmeasured=1"


# ---- E4: a wadachi/0.2 file is reported with code `version` and nothing else -

def _v2_session(tmp_path, spaced=False, garbage=False):
    shutil.copytree(ROOT / "conformance" / "valid" / "store", tmp_path / "store")
    f = next((tmp_path / "store" / "sessions").glob("*.jsonl"))
    lines = f.read_text().splitlines()
    header = json.loads(lines[0])
    header["format"] = "wadachi/0.2"
    header["brand_new_field"] = {"anything": [1, 2, 3]}
    first = json.dumps(header) if spaced else dumps(header)  # a 0.2 writer may canonicalise differently
    body = (["{garbage, not json"] if garbage else []) + lines[1:]
    f.write_text("\n".join([first] + body) + "\n")
    return f


def test_e4_single_file_reports_only_version(tmp_path):
    f = _v2_session(tmp_path)
    assert [p.code for p in validate_path(f)] == ["version"]


def test_e4_in_a_store_with_annotations_only_version_is_reported(tmp_path):
    _v2_session(tmp_path)
    assert (tmp_path / "store" / "annotations").is_dir()
    assert [p.code for p in validate_path(tmp_path / "store")] == ["version"]


def test_e4_cli_prints_only_the_version_problem(tmp_path, capsys):
    from wadachi.cli import main
    f = _v2_session(tmp_path)
    assert main(["validate", str(f)]) == 1
    out = capsys.readouterr()
    lines = [l for l in (out.out + out.err).splitlines() if ": " in l]  # skip the "1 problem(s)" summary
    assert len(lines) == 1 and ": version:" in lines[0]


NOT_ONLY_VERSION = ("E4: read_lines() checks 0.1 canonical form and JSON before the format is looked at, "
                    "so a 0.2 file is also reported with canonical/json problems")


@pytest.mark.xfail(strict=True, reason=NOT_ONLY_VERSION)
def test_e4_a_0_2_file_that_is_not_0_1_canonical_gets_only_version(tmp_path):
    f = _v2_session(tmp_path, spaced=True)
    assert [p.code for p in validate_path(f)] == ["version"]


@pytest.mark.xfail(strict=True, reason=NOT_ONLY_VERSION)
def test_e4_a_0_2_file_with_a_line_this_reader_cannot_parse_gets_only_version(tmp_path):
    f = _v2_session(tmp_path, garbage=True)
    assert [p.code for p in validate_path(f)] == ["version"]


@pytest.mark.xfail(strict=True, reason=NOT_ONLY_VERSION)
def test_e4_same_inside_a_store_with_annotations(tmp_path):
    _v2_session(tmp_path, spaced=True)
    assert [p.code for p in validate_path(tmp_path / "store")] == ["version"]


@pytest.mark.xfail(strict=True, reason="E4: a 0.2 session renamed away from its id still gets annotation-orphan / "
                                       "session-id style checks in a store, not only `version`")
def test_e4_renamed_0_2_file_in_a_store(tmp_path):
    f = _v2_session(tmp_path)
    f.rename(f.with_name("s_0000000000000000.jsonl"))
    assert [p.code for p in validate_path(tmp_path / "store")] == ["version"]
