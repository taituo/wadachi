"""Synthetic sessions only."""

import json
import sqlite3
import sys

import pytest

from wadachi.cli import main
from wadachi.convert.base import write_session
from wadachi.search import RESULT_LIMIT, index_path

SID = "s_1111111111111111"
OTHER = "s_2222222222222222"
EID = "e_0000000000000001"


def record(store, sid=SID, prompt="Ääkköset öljyä", harness="codex", day="2026-01-01"):
    header = {"type": "session", "id": sid, "harness": {"name": harness}, "cwd": "/work/" + harness,
              "started_at": day + "T00:00:00Z"}
    events = [
        (1, "prompt", {"text": prompt}),
        (1, "tool_call", {"tool": "exec", "args": json.dumps({"cmd": "compile --token fakeCanary"}),
                          "paths": ["src/parser.py"]}),
        (1, "tool_result", {"text": "built " + "x" * RESULT_LIMIT + " invisible"}),
        (1, "assistant_text", {"text": "Öljy valmis"}),
        (2, "steer", {"text": "öljy uudestaan", "extra": "skip"}),
        (2, "reasoning", {"text": "unsearchable"}),
    ]
    return write_session([header] + [{"id": f"e_{i:016x}", "turn": t, "type": k, "data": d}
                                     for i, (t, k, d) in enumerate(events, 1)], store)


@pytest.fixture
def store(tmp_path, monkeypatch):
    for name in ("CLAUDECODE", "CODEX_TOOL_CALL_ID", "OPENCODE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("WADACHI_STORE", str(tmp_path))
    record(tmp_path)
    return tmp_path


def test_search(store, capsys):
    def run(*args):
        assert main(["find", *args]) == 0
        return json.loads(capsys.readouterr().out)

    first, = run("Öljy")
    assert first["session"] == SID
    one, two = sorted(first["turns"], key=lambda t: t["turn"])
    assert {e["type"] for e in one["events"]} == {"prompt", "assistant_text"}
    assert two["events"][0]["type"] == "steer"
    assert run("ääkk", "ÖLJ")
    assert not run("aakko")
    assert not run("ääkk", "--exact")
    assert run("ääkköset", "--exact")
    assert run("ääkk", "valmis")[0]["match"] == "turn"
    assert not run("ääkk", "uudestaan")
    assert not run("unsearchable")
    assert run("parser.py") and run("compile") and run("built")
    assert not run("invisible")
    assert not run("missing")
    assert not run("OR")


def test_filters_and_order(store, capsys):
    record(store, OTHER, harness="opencode", day="2026-02-01")

    def sessions(*args):
        assert main(["find", *args]) == 0
        return [s["session"] for s in json.loads(capsys.readouterr().out)]

    assert sessions() == [OTHER, SID]
    assert sessions("--limit", "1") == [OTHER]
    assert sessions("compile", "--harness", "codex") == [SID]
    assert sessions("compile", "--project", "/open") == [OTHER]
    assert sessions("compile", "--path", "src/par", "--until", "2026-02-01") == [SID]
    assert not sessions("compile", "--path", "other")
    assert sessions("--since", "2026-02-01") == [OTHER]
    assert sessions("compile", "--since", "2026-02-01T01:00:00+01:00") == [OTHER]


@pytest.mark.parametrize("args", [["find"], ["find", "ääkk"], ["show", SID], ["show", "s_11", "1"]])
def test_output(store, args, monkeypatch, capsys):
    assert main(args) == 0
    assert "Ääkköset" not in capsys.readouterr().out
    assert main(args + ["--text"]) == 0
    assert "Ääkköset" in capsys.readouterr().out
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    assert main(args + ["--json"]) == 0
    assert "Ääkköset" not in capsys.readouterr().out
    assert main(args) == 0
    output = capsys.readouterr().out
    assert "Ääkköset" in output and "fakeCanary" not in output


def test_privacy(store, capsys):
    record(store, prompt='Authorization: Bearer plantedValue\nAPI_KEY=secondValue\n{"password":"thirdValue"}')
    assert main(["show", SID, "1", "--text"]) == 0
    output = capsys.readouterr().out
    assert "uudestaan" not in output and "[masked]" in output
    path = index_path(store)
    assert path.stat().st_mode & 0o777 == 0o600
    for secret in ("fakeCanary", "plantedValue", "secondValue", "thirdValue"):
        assert secret not in output and secret.encode() not in path.read_bytes()
        assert main(["find", secret]) == 0
        assert json.loads(capsys.readouterr().out) == []


@pytest.mark.parametrize("layer,value", [("secrets", ["/data/text"]), ("noise", True)])
def test_layer_change_removes_previously_searchable_text(store, layer, value, capsys):
    record(store, prompt="privateCanary")
    assert main(["find", "privateCanary"]) == 0
    assert SID in capsys.readouterr().out
    ann = store / "annotations" / layer / (SID + ".jsonl")
    ann.parent.mkdir(parents=True)
    ann.write_text(json.dumps({"on": EID, "v": value}))
    assert main(["find", "privateCanary"]) == 0
    assert SID not in capsys.readouterr().out
    assert b"privateCanary" not in index_path(store).read_bytes()
    ann.write_text(json.dumps({"on": SID, "v": value}))
    assert main(["find"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_refresh_rebuild_and_delete(store, capsys):
    def hits(word):
        assert main(["find", word]) == 0
        return json.loads(capsys.readouterr().out)

    assert hits("ääkk")
    path = index_path(store)
    path.write_bytes(b"damaged index")
    assert hits("ääkk")
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version=999")
    db.close()
    assert hits("ääkk")
    source = record(store, prompt="changed")
    assert hits("changed") and not hits("ääkk")
    source.unlink()
    assert not hits("changed")


def test_zstd(store, capsys):
    zstd = pytest.importorskip("zstandard")
    source = record(store)
    source.with_suffix(".jsonl.zst").write_bytes(zstd.ZstdCompressor().compress(source.read_bytes()))
    source.unlink()
    assert main(["find", "ääkk"]) == 0
    assert EID in capsys.readouterr().out


def test_top_three_counts_distinct_sessions(store, monkeypatch, capsys):
    import runpy
    from pathlib import Path

    for n in range(2, 5):
        record(store, "s_" + str(n) * 16)
    questions = store / "test.tsv"
    questions.write_text(f"öljy\t{SID}\nöljy\ts_4444444444444444\n", encoding="utf-8")
    script = Path(__file__).resolve().parents[1] / "scripts/top3.py"
    monkeypatch.setattr(sys, "argv", [str(script), str(questions)])
    runpy.run_path(str(script), run_name="__main__")
    assert capsys.readouterr().out == "Top three: 1/2 (50.0%)\n"


def test_bad_files_isolated_and_retried(store, capsys):
    record(store, OTHER, prompt="visibleOnlyHere")
    assert main(["find", "visibleOnlyHere"]) == 0
    assert OTHER in capsys.readouterr().out
    folder = store / "sessions"
    (folder / "stray.jsonl").write_text("stray")
    source = folder / (OTHER + ".jsonl")
    with source.open("a") as out:
        out.write("{")
    assert main(["find", "compile"]) == 0
    output = capsys.readouterr()
    assert SID in output.out and OTHER not in output.out and "skipped: 2" in output.err
    record(store, OTHER)
    layer = store / "annotations/noise" / (OTHER + ".jsonl")
    layer.parent.mkdir(parents=True)
    layer.write_text("{")
    assert main(["find"]) == 0
    output = capsys.readouterr()
    assert SID in output.out and OTHER not in output.out and "skipped: 2" in output.err
    layer.unlink()
    assert main(["find"]) == 0
    assert OTHER in capsys.readouterr().out


def test_prose_and_credentials(store, capsys):
    prose = "tests pass now, a basic idea, token budget, token count, the secret sauce"
    forms = ["sk_live_", "glpat-", "AIza", "hf_", "npm_", "mysql -p", "PGPASSWORD=",
             "secret_key=", "clientSecret=", "Authorization: token ", "--password ", "Bearer "]
    record(store, prompt=prose + "\n" + "\n".join(f + "fictionalCanary123" for f in forms))
    assert main(["show", SID, "1", "--text"]) == 0
    output = capsys.readouterr().out
    assert prose in output and "fictionalCanary" not in output
    assert b"fictionalCanary" not in index_path(store).read_bytes()


def test_deleted_session_removed_from_cache(store, capsys):
    source = record(store, prompt="retiredCanary")
    assert main(["find", "retiredCanary"]) == 0
    assert SID in capsys.readouterr().out
    source.unlink()
    assert main(["find", "retiredCanary"]) == 0
    assert b"retiredCanary" not in index_path(store).read_bytes()


def test_rank_limits_and_counts(store, capsys):
    source = record(store, prompt="common")
    with source.open("a") as out:
        for i in range(20):
            event = {"id": f"e_{i + 10:016x}", "turn": i // 4 + 1,
                     "type": "assistant_text", "data": {"text": "common"}}
            out.write(json.dumps(event) + "\n")
    for args, expected in (([], 3), (["--per-session", "4"], 4)):
        assert main(["find", "common", *args]) == 0
        row, = json.loads(capsys.readouterr().out)
        assert row["matched_turns"] == 5 and row["matched_events"] == 21
        assert len(row["turns"]) == expected
        assert all(len(t["events"]) == 2 for t in row["turns"])


def test_overview_and_full_turn(store, capsys):
    record(store, prompt="long " * 120 + "endmarker")
    assert main(["show", SID, "--text"]) == 0
    overview = capsys.readouterr().out
    assert "endmarker" not in overview and "tool_call" not in overview
    assert main(["show", SID, "1", "--text"]) == 0
    turn = capsys.readouterr().out
    assert "endmarker" in turn and "tool_call" in turn and "invisible" not in turn


def test_calling_session_and_agent_pty(store, monkeypatch, capsys):
    from wadachi.ids import session_id

    current = session_id("claude-code", "constructed")
    record(store, current, harness="claude-code")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "constructed")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    assert main(["find", "ääkk"]) == 0
    output = capsys.readouterr().out
    assert SID in output and current not in output and "Ääkköset" not in output
    assert main(["find", "--include-current"]) == 0
    assert current in capsys.readouterr().out


def test_family_scope_and_hidden_parent(store, capsys):
    child = record(store, OTHER)
    record(store, "s_3333333333333333")
    lines = child.read_text().splitlines()
    header = json.loads(lines[0])
    header["parent"] = {"session": SID, "relation": "fork", "event": EID}
    header["how"] = {"parent.relation": "inferred:title-fork"}
    write_session([header, *map(json.loads, lines[1:])], store)
    assert main(["tree", SID]) == 0
    root, branch = json.loads(capsys.readouterr().out)
    assert root["session"] == SID and branch["session"] == OTHER
    assert branch["parent"] == {**header["parent"], "inferred": True}
    assert main(["find", "compile", "--family", OTHER]) == 0
    assert {s["session"] for s in json.loads(capsys.readouterr().out)} == {SID, OTHER}
    layer = store / "annotations/noise" / (SID + ".jsonl")
    layer.parent.mkdir(parents=True)
    layer.write_text(json.dumps({"on": SID, "v": True}))
    assert main(["tree", OTHER]) == 0
    assert SID not in capsys.readouterr().out


def test_constructed_views_are_explicit_and_read_only(store, capsys):
    record(store, OTHER, prompt="another question --token hiddenValue")
    before = {p: p.read_bytes() for p in (store / "sessions").iterdir()}
    assert main(["fork", SID, "--at", "1"]) == 0
    fork = json.loads(capsys.readouterr().out)
    assert fork["constructed"] and fork["kind"] == "fork"
    assert all("text" not in e for e in fork["turns"][0]["events"])
    assert main(["frankenstein", "s_22:1", "s_11:1-1", "--text"]) == 0
    output = capsys.readouterr().out
    assert "another question" in output and "hiddenValue" not in output and "compile" not in output
    result = json.loads(output)
    assert result["constructed"] and [t["session"] for t in result["turns"]] == [OTHER, SID]
    assert result["turns"][0]["events"][0]["event"] == EID
    assert {p: p.read_bytes() for p in (store / "sessions").iterdir()} == before


def test_incomplete_or_hidden_turn_aborts_assembly(store, capsys):
    for args in (["fork", SID, "--at", "2"], ["frankenstein", "s_11:1", "s_11:1"],
                 ["frankenstein", "s_11:3-1"], ["frankenstein", "s_11:55"]):
        assert main([*args, "--text"]) == 1
        assert not capsys.readouterr().out
    layer = store / "annotations/secrets" / (SID + ".jsonl")
    layer.parent.mkdir(parents=True)
    layer.write_text(json.dumps({"on": EID, "v": ["/data/text"]}))
    assert main(["fork", SID, "--at", "1", "--text"]) == 1
    assert not capsys.readouterr().out


@pytest.mark.parametrize("reason", ["interrupt", "hidden_reply", "hidden_steer", "truncated", "empty", "error"])
def test_cut_cannot_turn_narration_into_a_final_reply(store, capsys, reason):
    source = record(store)
    lines = [json.loads(line) for line in source.read_text().splitlines()][:5]
    final = {"id": "e_ffffffffffffffff", "turn": 1, "type": "assistant_text", "data": {"text": "finished"}}
    if reason in ("interrupt", "error"):
        final["type"] = reason
    elif reason == "truncated":
        final["data"]["text_truncated"] = True
    elif reason == "empty":
        final["data"] = {}
    else:
        if reason == "hidden_steer":
            final["type"] = "steer"
        layer = store / "annotations/noise" / (SID + ".jsonl")
        layer.parent.mkdir(parents=True)
        layer.write_text(json.dumps({"on": final["id"], "v": True}))
    write_session([*lines, final], store)
    for args in (["fork", SID, "--at", "1"], ["frankenstein", SID + ":1"]):
        assert main([*args, "--text"]) == 1
        assert not capsys.readouterr().out
    write_session(lines, store)
    assert main(["fork", SID, "--at", "1"]) == 0


@pytest.mark.parametrize("broken", ["none", "session", "layer"])
def test_idle_search_does_not_read_records_or_write_index(store, broken, monkeypatch, capsys):
    import os
    from wadachi import search

    if broken != "none":
        source = record(store, OTHER)
        if broken == "layer":
            source = store / "annotations/noise" / source.name
            source.parent.mkdir(parents=True)
        with source.open("a") as out:
            out.write("{")
    assert main(["find", "compile"]) == 0
    before = capsys.readouterr()
    path = index_path(store)
    os.utime(path, (1000, 1000))
    info = path.stat()
    contents = path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(search, "_add", lambda *args: pytest.fail("unchanged record read"))
        guard = sqlite3.connect(path)
        try:
            guard.execute("BEGIN IMMEDIATE")
            assert main(["find", "compile"]) == 0
        finally:
            guard.close()
    assert before == capsys.readouterr()
    assert info.st_mtime_ns == path.stat().st_mtime_ns
    assert info.st_ctime_ns == path.stat().st_ctime_ns
    assert contents == path.read_bytes()
