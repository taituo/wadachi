"""Audit F: fetching and reading sources. Constructed data only, home=/home/user."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from support import CC_PARENT, ToyDir, toy_record
from wadachi import dump as dumping
from wadachi.cli import main
from wadachi.convert import REGISTRY, base, claude_code
from wadachi.validate import validate_store

sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731


@pytest.fixture
def toy(tmp_path, monkeypatch):
    """A registry holding only a constructed JSONL converter over tmp_path/src."""
    (tmp_path / "src").mkdir()
    adapter = ToyDir(tmp_path / "src")
    for name in list(REGISTRY):
        monkeypatch.delitem(REGISTRY, name)
    monkeypatch.setitem(REGISTRY, "toy", adapter)
    for var in ("TOY_SELF_ID", "HERDR_PANE_ID"):
        monkeypatch.delenv(var, raising=False)
    return adapter, tmp_path / "store"


def sessions_in(store):
    return sorted((store / "sessions").glob("*.jsonl"))


# ---- F1: live JSONL ---------------------------------------------------------

def test_f1_half_written_last_line_is_neither_read_nor_hashed(tmp_path):
    complete = CC_PARENT.read_bytes()
    live = tmp_path / "live.jsonl"
    live.write_bytes(complete + b'{"type":"user","message":{"role":"us')
    snap = base.read_jsonl(live)
    assert snap.data == complete and sha(snap.data) == sha(complete)
    assert snap.data.endswith(b"\n") and len(snap.records) == complete.count(b"\n") - complete.count(b"\n\n")


def test_f1_header_hash_covers_exactly_the_bytes_up_to_the_last_lf(tmp_path):
    complete = CC_PARENT.read_bytes()
    live = tmp_path / "live.jsonl"
    live.write_bytes(complete + b'{"type":"assistant","mess')
    reference = tmp_path / "ref.jsonl"
    reference.write_bytes(complete)
    a = base.convert(claude_code, next(claude_code.sessions([live])))
    b = base.convert(claude_code, next(claude_code.sessions([reference])))
    assert a[0]["files"]["f1"]["sha256"] == sha(complete) == b[0]["files"]["f1"]["sha256"]
    assert a[1:] == b[1:]


def test_f1_file_without_any_lf_yields_an_empty_snapshot_not_an_error(tmp_path):
    f = tmp_path / "x.jsonl"
    f.write_bytes(b'{"type":"user"')
    snap = base.read_jsonl(f)
    assert snap.data == b"" and snap.records == []


def test_f1_rewrite_during_conversion_cannot_change_hash_or_kept_raw(toy, monkeypatch):
    adapter, store = toy
    src = adapter.directory / "a.jsonl"
    src.write_text(toy_record("A", "first"))
    original = src.read_bytes()

    real_map = adapter.map_record

    def rewriting_map(position, rec):
        src.write_text(toy_record("A", "REWRITTEN after the read"))  # truncate + rewrite mid-conversion
        return real_map(position, rec)

    monkeypatch.setattr(adapter, "map_record", rewriting_map)
    assert dumping.dump(store, keep_raw=True) == 0
    header = json.loads(sessions_in(store)[0].read_text().splitlines()[0])
    assert header["files"]["f1"]["sha256"] == sha(original)
    assert (store / "raw" / sha(original)).read_bytes() == original


@pytest.mark.xfail(strict=True, reason="F1: with --from-herdr/--self the id is picked at discovery, but the file is "
                                       "read again later; a file replaced in between is stored as a different session "
                                       "with converted=1 and failed=0")
def test_f1_file_replaced_between_discover_and_read_is_not_stored_as_the_selected_session(toy, monkeypatch):
    adapter, store = toy
    src = adapter.directory / "a.jsonl"
    src.write_text(toy_record("A", "the session herdr named"))
    adapter.after_discover = lambda: src.write_text(toy_record("B", "a different session, written later"))
    monkeypatch.setattr(dumping, "herdr_sessions", lambda pane_id=None: {"toy": {"A"}})
    assert dumping.dump(store, from_herdr=True) == 0
    ids = [json.loads(p.read_text().splitlines()[0])["native_id"] for p in sessions_in(store)]
    assert ids == ["A"] or ids == []  # either the selected session or an error, never B


def test_f1_invalid_json_in_a_complete_line_fails_the_session_not_the_run(toy, capsys):
    adapter, store = toy
    (adapter.directory / "a.jsonl").write_text(toy_record("A"))
    (adapter.directory / "b.jsonl").write_text('{"id":"B"\n')
    assert dumping.dump(store) == 1
    assert capsys.readouterr().out.strip() == "toy: converted=1 skipped=0 failed=1"


# ---- F2: OpenCode SQLite ----------------------------------------------------

def _wal_db(directory: Path):
    p = directory / "x.db"
    w = sqlite3.connect(p)
    w.execute("PRAGMA journal_mode=WAL")
    w.execute("PRAGMA wal_autocheckpoint=0")
    w.execute("CREATE TABLE a(n)")
    w.execute("CREATE TABLE b(n)")
    w.commit()
    return p, w


def _backup_rows(path, sql):
    with base.sqlite_backup(path) as copy:
        c = sqlite3.connect(copy)
        try:
            return c.execute(sql).fetchall(), copy.read_bytes()
        finally:
            c.close()


def test_f2_backup_includes_committed_wal_rows_a_plain_file_copy_misses(tmp_path):
    p, w = _wal_db(tmp_path)
    w.execute("INSERT INTO a VALUES (1)")
    w.commit()
    plain = tmp_path / "plain.db"
    plain.write_bytes(p.read_bytes())  # what a naive copy of the main file sees
    with pytest.raises(sqlite3.OperationalError):  # even the schema is still only in the WAL
        sqlite3.connect(plain).execute("SELECT count(*) FROM a")
    rows, _ = _backup_rows(p, "SELECT count(*) FROM a")
    assert rows == [(1,)]
    w.close()


WRITER = """
import sqlite3, sys, os
c = sqlite3.connect(sys.argv[1], isolation_level=None)
c.execute("PRAGMA journal_mode=WAL")
i = 0
while not os.path.exists(sys.argv[2]):
    c.execute("BEGIN"); c.execute("INSERT INTO a VALUES (?)", (i,)); c.execute("INSERT INTO b VALUES (?)", (i,)); c.execute("COMMIT")
    i += 1
"""


def test_f2_backup_is_a_consistent_snapshot_while_another_process_writes(tmp_path):
    p, w = _wal_db(tmp_path)
    w.close()
    stop = tmp_path / "stop"
    proc = subprocess.Popen([sys.executable, "-c", WRITER, str(p), str(stop)])
    try:
        time.sleep(0.2)
        seen = set()
        for _ in range(40):
            with base.sqlite_backup(p) as copy:
                c = sqlite3.connect(copy)
                try:
                    assert c.execute("PRAGMA integrity_check").fetchone() == ("ok",)
                    na = c.execute("SELECT count(*) FROM a").fetchone()[0]
                    nb = c.execute("SELECT count(*) FROM b").fetchone()[0]
                finally:
                    c.close()
            assert na == nb  # each writer transaction is all-or-nothing in the copy
            seen.add(na)
        assert len(seen) > 1, "the writer made no progress during the test"
    finally:
        stop.write_text("x")
        proc.wait(timeout=20)


def test_f2_snapshot_hash_is_of_the_backup_copy_which_differs_from_the_file_on_disk(tmp_path):
    p, w = _wal_db(tmp_path)
    w.execute("INSERT INTO a VALUES (1)")
    w.commit()
    w.close()
    _, data = _backup_rows(p, "SELECT 1")
    assert sha(data) != sha(p.read_bytes())  # SPEC 3.3 allows this, but nobody can sha256sum the source to compare
    # Bytes 96..100 of a SQLite file hold the version number of the library that last wrote it:
    version_number = sqlite3.sqlite_version_info[0] * 1_000_000 + sqlite3.sqlite_version_info[1] * 1_000 + sqlite3.sqlite_version_info[2]
    assert int.from_bytes(data[96:100], "big") == version_number  # so f1.sha256 depends on the host's libsqlite3
    assert _backup_rows(p, "SELECT 1")[1] == data  # deterministic on one host


def test_f2_live_wal_in_a_read_only_directory_still_converts(tmp_path):
    p, w = _wal_db(tmp_path)
    w.execute("INSERT INTO a VALUES (1)")
    w.commit()
    os.chmod(tmp_path, 0o555)
    try:
        assert _backup_rows(p, "SELECT count(*) FROM a")[0] == [(1,)]
    finally:
        os.chmod(tmp_path, 0o755)
        w.close()


@pytest.mark.xfail(strict=True, reason="F2: a cleanly closed WAL-mode database in a read-only directory, as with "
                                       "docs/containers.md's --ro-bind, cannot be read: mode=ro still needs to create -shm")
def test_f2_closed_wal_database_in_a_read_only_directory(tmp_path):
    _closed_wal_db_readonly(tmp_path, "dir")


def test_f2_closed_wal_database_that_is_a_read_only_file_in_a_writable_directory(tmp_path):
    _closed_wal_db_readonly(tmp_path, "file")


def _closed_wal_db_readonly(tmp_path, what):
    p, w = _wal_db(tmp_path)
    w.execute("INSERT INTO a VALUES (1)")
    w.commit()
    w.close()
    assert not (tmp_path / "x.db-wal").exists()
    os.chmod(tmp_path if what == "dir" else p, 0o555 if what == "dir" else 0o444)
    try:
        assert _backup_rows(p, "SELECT count(*) FROM a")[0] == [(1,)]
    finally:
        os.chmod(tmp_path, 0o755)
        os.chmod(p, 0o644)


def test_f2_not_a_database_is_a_counted_failure_not_a_crash(tmp_path, monkeypatch, capsys):
    bad = tmp_path / "opencode.db"
    bad.write_bytes(b"SQLite format 3\x00" + b"\x00" * 50)  # truncated header
    monkeypatch.setenv("OPENCODE_DB", str(bad))
    assert dumping.dump(tmp_path / "store", harness="opencode") == 1
    assert capsys.readouterr().out.strip() == "opencode: converted=0 skipped=0 failed=1"


def test_f2_backups_per_dump_do_not_scale_with_the_number_of_sessions(tmp_path, monkeypatch):
    """Pin: discovery makes one full copy and all sessions share a second one (not one per session)."""
    from test_opencode import ConstructedDB
    db = ConstructedDB(tmp_path / "o.sqlite")
    for i in range(5):
        sid = f"ses_{i}"
        db.session(sid)
        db.text(sid, f"msg_{i}", f"prt_{i}")
    db.commit()
    db.c.close()
    monkeypatch.setenv("OPENCODE_DB", str(tmp_path / "o.sqlite"))
    calls = []
    real = base.sqlite_backup
    monkeypatch.setattr(base, "sqlite_backup", lambda path: (calls.append(path), real(path))[1])
    assert dumping.dump(tmp_path / "store", harness="opencode") == 0
    assert len(calls) == 2, calls


# ---- F3: concurrent runs and atomic writes ----------------------------------

@pytest.mark.xfail(strict=True, reason="F3: write_session truncates and rewrites the final file in place; "
                                       "no temporary file + os.replace")
def test_f3_write_session_replaces_atomically(tmp_path, monkeypatch):
    moves = []
    for owner, name in ((os, "replace"), (os, "rename"), (Path, "replace"), (Path, "rename")):
        real = getattr(owner, name)
        monkeypatch.setattr(owner, name, lambda *a, _r=real, _n=name, **k: (moves.append(_n), _r(*a, **k))[1])
    lines = base.convert(claude_code, next(claude_code.sessions([CC_PARENT])))
    base.write_session(lines, tmp_path / "store")
    assert moves


@pytest.mark.xfail(strict=True, reason="F3: a reader polling the store sees an empty or half-written session file "
                                       "while dump rewrites it")
def test_f3_reader_never_sees_a_partial_session(tmp_path):
    lines = base.convert(claude_code, next(claude_code.sessions([CC_PARENT])))
    lines[0]["x"] = {"padding": "x" * (6 * 1024 * 1024)}  # large enough to make the write window observable
    out = tmp_path / "store" / "sessions" / f"{lines[0]['id']}.jsonl"
    base.write_session(lines, tmp_path / "store")
    full = out.stat().st_size
    stop, bad = threading.Event(), []

    def reader():
        while not stop.is_set():
            try:
                n = len(out.read_bytes())
            except FileNotFoundError:
                continue
            if n != full:
                bad.append(n)

    t = threading.Thread(target=reader)
    t.start()
    try:
        for _ in range(30):
            base.write_session(lines, tmp_path / "store")
            if bad:
                break
    finally:
        stop.set()
        t.join()
    assert not bad, f"observed a session file of {bad[0]} bytes, complete is {full}"


@pytest.mark.xfail(strict=True, reason="F3: a partial raw blob (crash or a concurrent dump mid-write) makes every later "
                                       "dump --keep-raw raise DumpError and abort, instead of repairing the blob")
def test_f3_partial_raw_blob_is_repaired_not_fatal(toy):
    adapter, store = toy
    src = adapter.directory / "a.jsonl"
    src.write_text(toy_record("A"))
    data = src.read_bytes()
    (store / "raw").mkdir(parents=True)
    (store / "raw" / sha(data)).write_bytes(data[:5])  # what write_bytes leaves if interrupted
    assert dumping.dump(store, keep_raw=True) == 0
    assert (store / "raw" / sha(data)).read_bytes() == data


def test_f3_dump_has_no_lock(toy):
    # Pin: no flock/lockfile/O_EXCL anywhere in the dump path. Two runs are safe only by accident of
    # writing identical bytes (see the two xfails above for where that stops being safe).
    text = "".join((Path(dumping.__file__).parent / n).read_text() for n in ("dump.py", "convert/base.py"))
    assert not any(w in text for w in ("flock", "lockf", "O_EXCL", ".lock", "tempfile.mkstemp", "os.replace"))


def test_f3_repeated_dump_is_idempotent(toy, capsys):
    adapter, store = toy
    (adapter.directory / "a.jsonl").write_text(toy_record("A"))
    assert dumping.dump(store) == 0
    first = sessions_in(store)[0].read_bytes()
    assert dumping.dump(store) == 0
    assert sessions_in(store)[0].read_bytes() == first
    assert capsys.readouterr().out.splitlines()[-1] == "toy: converted=0 skipped=1 failed=0"


# ---- F4: paths --------------------------------------------------------------

def test_f4_display_path_rewrites_home_without_resolving_symlinks(tmp_path, monkeypatch):
    real, link = tmp_path / "real", tmp_path / "link"
    (real / ".claude").mkdir(parents=True)
    link.symlink_to(real)
    monkeypatch.setenv("HOME", str(link))
    assert base.display_path(link / ".claude" / "s.jsonl") == "~/.claude/s.jsonl"
    # The same file reached through the real path is not under $HOME as spelled, so it stays absolute:
    assert base.display_path(real / ".claude" / "s.jsonl") == str(real / ".claude" / "s.jsonl")


def test_f4_home_prefix_sibling_is_not_rewritten(monkeypatch):
    monkeypatch.setenv("HOME", "/home/user")
    assert base.display_path(Path("/home/username/x")) == "/home/username/x"
    assert base.display_path(Path("/home/user/x")) == "~/x"
    assert base.display_path(Path("/home/user")) == "~"


@pytest.mark.parametrize("home", ["", "/", "/home/user/"])
def test_f4_odd_home_values_do_not_rewrite_every_path(monkeypatch, home):
    monkeypatch.setenv("HOME", home)
    assert base.display_path(Path("/etc/x")) == "/etc/x"


def test_f4_provenance_path_depends_on_the_converting_hosts_home(tmp_path, monkeypatch):
    """Same bytes, mounted at the same place, dumped under two $HOME values: different header bytes."""
    mount = tmp_path / "mnt" / "run"
    (mount / ".claude" / "projects" / "p").mkdir(parents=True)
    (mount / ".claude" / "projects" / "p" / "s.jsonl").write_bytes(CC_PARENT.read_bytes())
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(mount / ".claude"))
    out = []
    for home in (str(mount), "/home/user"):
        monkeypatch.setenv("HOME", home)
        inp = next(claude_code.sessions([]))
        out.append(base.convert(claude_code, inp)[0])
    assert out[0]["id"] == out[1]["id"]  # ids come from the native id, as docs/containers.md promises
    assert out[0]["files"]["f1"]["path"].startswith("~/") and out[1]["files"]["f1"]["path"].startswith("/")
    assert out[0] != out[1]


@pytest.mark.xfail(strict=True, reason="F4: an unchanged-hash skip keeps the stored header, so its provenance path "
                                       "keeps pointing at a location the source has since left")
def test_f4_skipped_session_header_follows_a_moved_source(toy):
    adapter, store = toy
    a = adapter.directory / "a.jsonl"
    a.write_text(toy_record("A"))
    assert dumping.dump(store) == 0
    b = adapter.directory / "moved.jsonl"
    a.rename(b)
    assert dumping.dump(store) == 0
    header = json.loads(sessions_in(store)[0].read_text().splitlines()[0])
    assert header["files"]["f1"]["path"].endswith("moved.jsonl")


@pytest.mark.xfail(strict=True, reason="F4: a non-UTF-8 file name is rewritten to U+FFFD in the header (section_2), "
                                       "so the recorded provenance path no longer names the file")
def test_f4_non_utf8_file_name_is_recorded_faithfully(toy):
    adapter, store = toy
    (adapter.directory / os.fsdecode(b"bad-\xff.jsonl")).write_text(toy_record("A"))
    assert dumping.dump(store) == 0
    header = json.loads(sessions_in(store)[0].read_text().splitlines()[0])
    assert "\ufffd" not in header["files"]["f1"]["path"]


@pytest.mark.xfail(strict=True, reason="F4: with a path-derived id (no native id) a non-UTF-8 file name cannot be hashed: "
                                       "UnicodeEncodeError is counted as failed=1 and the session is not stored")
def test_f4_non_utf8_file_name_without_native_id_is_stored(toy, capsys):
    adapter, store = toy
    adapter.no_native_id = True
    (adapter.directory / os.fsdecode(b"bad-\xff.jsonl")).write_text(toy_record("A"))
    assert dumping.dump(store) == 0
    assert len(sessions_in(store)) == 1


@pytest.mark.xfail(strict=True, reason="F4: two files with one native id share one output; the last in sort order wins "
                                       "even if shorter, and each run rewrites both (converted=2 forever)")
def test_f4_same_native_id_under_two_paths(toy, capsys):
    adapter, store = toy
    (adapter.directory / "a.jsonl").write_text(toy_record("SAME", "one") + toy_record("SAME", "two") + toy_record("SAME", "three"))
    (adapter.directory / "b.jsonl").write_text(toy_record("SAME", "one"))  # a truncated copy, sorted last
    assert dumping.dump(store) == 0
    assert dumping.dump(store) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-1] == "toy: converted=0 skipped=2 failed=0"  # stable on the second run
    kept = sessions_in(store)[0].read_text().splitlines()
    assert len(kept) == 1 + 3  # header and the longer copy's events


def test_f4_same_native_id_two_paths_pin_current_behaviour(toy, capsys):
    adapter, store = toy
    (adapter.directory / "a.jsonl").write_text(toy_record("SAME", "one") + toy_record("SAME", "two"))
    (adapter.directory / "b.jsonl").write_text(toy_record("SAME", "one"))
    assert dumping.dump(store) == 0
    assert capsys.readouterr().out.strip() == "toy: converted=2 skipped=0 failed=0"
    assert len(sessions_in(store)) == 1
    assert len(sessions_in(store)[0].read_text().splitlines()) == 1 + 1  # the shorter copy replaced the longer


# ---- F5: --from-herdr and --self --------------------------------------------

def _snapshot(*panes):
    return json.dumps({"result": {"snapshot": {"panes": list(panes)}}})


def _herdr(monkeypatch, stdout=None, missing=False):
    def run(cmd, **kw):
        if missing:
            raise FileNotFoundError("herdr")
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")
    monkeypatch.setattr(dumping.subprocess, "run", run)


def test_f5_missing_herdr_is_a_named_error_and_nothing_is_dumped(toy, monkeypatch, capsys):
    adapter, store = toy
    (adapter.directory / "a.jsonl").write_text(toy_record("A"))
    _herdr(monkeypatch, missing=True)
    assert main(["dump", "--store", str(store), "--from-herdr"]) == 2
    assert "cannot read Herdr's session snapshot" in capsys.readouterr().err
    assert not store.exists() or not sessions_in(store)


LEAKS = pytest.mark.xfail(strict=True, raises=(AttributeError, TypeError),
                          reason="F5: a snapshot of valid JSON with the wrong shape raises AttributeError/TypeError "
                                 "outside herdr_sessions' try block, so dump crashes with a traceback")


@pytest.mark.parametrize("bad", [
    "", "not json", "{}", '{"result": null}',
    pytest.param(json.dumps({"result": {"snapshot": []}}), marks=LEAKS),
    pytest.param(json.dumps({"result": {"snapshot": {"panes": None}}}), marks=LEAKS),
    pytest.param(json.dumps({"result": {"snapshot": {"panes": [1]}}}), marks=LEAKS),
    pytest.param(json.dumps({"result": {"snapshot": {"panes": [{"agent_session": 5}]}}}), marks=LEAKS),
])
def test_f5_malformed_snapshot_is_a_named_error(toy, monkeypatch, bad):
    _herdr(monkeypatch, stdout=bad)
    with pytest.raises(dumping.DumpError):
        dumping.herdr_sessions()


def test_f5_stale_snapshot_id_is_counted_failed(toy, monkeypatch, capsys):
    adapter, store = toy
    (adapter.directory / "a.jsonl").write_text(toy_record("A"))
    _herdr(monkeypatch, stdout=_snapshot(
        {"pane_id": "w1:p1", "agent": "toy", "agent_session": {"kind": "id", "value": "A"}},
        {"pane_id": "w1:p2", "agent": "toy", "agent_session": {"kind": "id", "value": "GONE"}}))
    assert dumping.dump(store, from_herdr=True) == 1
    assert capsys.readouterr().out.strip() == "toy: converted=1 skipped=0 failed=1"  # the id GONE is not named


@pytest.mark.xfail(strict=True, reason="F5: panes whose agent is stopped/exited are dropped from --from-herdr, "
                                       "which are the sessions that just finished and are about to be lost")
def test_f5_finished_panes_are_still_dumped(toy, monkeypatch):
    adapter, store = toy
    (adapter.directory / "a.jsonl").write_text(toy_record("A"))
    _herdr(monkeypatch, stdout=_snapshot(
        {"pane_id": "w1:p1", "agent": "toy", "agent_status": "exited", "agent_session": {"kind": "id", "value": "A"}}))
    assert dumping.dump(store, from_herdr=True) == 0
    assert len(sessions_in(store)) == 1


def test_f5_same_id_for_two_harnesses_selects_only_within_each(toy, monkeypatch, capsys):
    adapter, store = toy
    (adapter.directory / "a.jsonl").write_text(toy_record("SHARED"))
    other = ToyDir(adapter.directory)
    other.HARNESS = "toy2"
    monkeypatch.setitem(REGISTRY, "toy2", other)
    _herdr(monkeypatch, stdout=_snapshot(
        {"pane_id": "w1:p1", "agent": "toy", "agent_session": {"kind": "id", "value": "SHARED"}}))
    assert dumping.dump(store, from_herdr=True) == 0
    assert capsys.readouterr().out.splitlines() == ["toy: converted=1 skipped=0 failed=0",
                                                    "toy2: converted=0 skipped=0 failed=0"]


def test_f5_two_exact_self_ids_refuse_to_guess(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "c")
    monkeypatch.setenv("CODEX_THREAD_ID", "x")
    with pytest.raises(dumping.DumpError):
        dumping.dump(tmp_path / "store", self_only=True)


def _claude_session(path: Path, sid: str, cwd: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"type": "user", "sessionId": sid, "cwd": cwd, "uuid": "u-" + sid,
                                "timestamp": "2031-01-02T03:04:05.000Z", "message": {"role": "user", "content": "Invented."}}) + "\n")


@pytest.mark.xfail(strict=True, reason="F5: --self without an exact id falls back to the newest session recorded in the "
                                       "current directory; with two live agents in one directory it can dump the other one "
                                       "and exits 0 (a note goes to stderr only)")
def test_f5_self_fallback_does_not_guess_between_two_sessions_in_one_directory(tmp_path, monkeypatch, capsys):
    work = tmp_path / "work"
    work.mkdir()
    home = tmp_path / "claude"
    _claude_session(home / "projects" / "p" / "mine.jsonl", "mine", str(work))
    _claude_session(home / "projects" / "p" / "other.jsonl", "other", str(work))
    os.utime(home / "projects" / "p" / "other.jsonl", (time.time() + 100, time.time() + 100))  # the other agent wrote last
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    for v in ("CLAUDE_CODE_SESSION_ID", "HERDR_PANE_ID"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.chdir(work)
    rc = dumping.dump(tmp_path / "store", harness="claude-code", self_only=True)
    ids = {json.loads(p.read_text().splitlines()[0])["native_id"] for p in sessions_in(tmp_path / "store")}
    assert rc != 0 or "other" not in ids, (rc, ids)


def test_f5_self_with_exact_id_ignores_cwd(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    home = tmp_path / "claude"
    _claude_session(home / "projects" / "p" / "mine.jsonl", "mine", "/home/user/elsewhere")
    _claude_session(home / "projects" / "p" / "other.jsonl", "other", str(work))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "mine")
    monkeypatch.chdir(work)
    assert dumping.dump(tmp_path / "store", harness="claude-code", self_only=True) == 0
    ids = [json.loads(p.read_text().splitlines()[0])["native_id"] for p in sessions_in(tmp_path / "store")]
    assert ids == ["mine"]
    assert validate_store(tmp_path / "store") == []
