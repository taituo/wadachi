"""`wadachi open`, `dump --from-rex` and `service`, against a constructed rex command."""

import json
import plistlib
import struct
import sys
from pathlib import Path

import pytest

from wadachi import dump as dumping
from wadachi import live, service
from wadachi.cli import main

U = [f"00000000-0000-4000-8000-00000000000{n}" for n in range(8)]

FAKE = f"""#!{sys.executable}
import json, sys
from pathlib import Path
here = Path(__file__).parent
world = json.loads((here / "world.json").read_text())
args = sys.argv[1:]
with open(here / "calls", "a") as f:
    f.write(json.dumps(args) + "\\n")
if args[0] == "new":
    sys.exit(0)
if args[0] != "--autostart=false" or world.get("down"):
    sys.exit(1)
args = args[1:]
if args[:2] == ["server", "status"]:
    out = {{"host_id": "host", "instance_id": world["instance"], "started_at": "then"}}
elif args[0] == "ls":
    out = {{"sessions": [{{"session_id": s, "label": b["label"]}} for s, b in world["sessions"].items()]}}
elif args[:2] == ["block", "ls"]:
    s = args[args.index("-s") + 1]
    out = {{"blocks": [{{"block_id": "block:" + s, "label": "shell", "window_id": "window:" + s,
                        "flavor": "com.superlogical.terminal.shell"}}]}}
else:
    b = world["sessions"][args[args.index("-s") + 1]]
    if b.get("broken"):
        sys.exit(1)
    out = {{"process": {{"foreground": {{"pid": b["pid"], "name": b["name"], "cwd": b.get("cwd")}}}},
           "title": {{"title": b.get("title", "")}}, "program_status": {{"records": [{{"state": b.get("state", "idle")}}]}}}}[args[-1]]
print(json.dumps(out))
"""


class World:
    def __init__(self, path, monkeypatch):
        self.path, self.argv = path, {}
        self.data = {"instance": "one", "sessions": {}}
        command = path / "rex"
        command.write_text(FAKE)
        command.chmod(0o755)
        monkeypatch.setenv("WADACHI_REX", str(command))
        monkeypatch.setattr(live, "argv_of", lambda pid: self.argv.get(pid, []))
        self.put()

    def put(self, **changes):
        self.data.update(changes)
        (self.path / "world.json").write_text(json.dumps(self.data))

    def add(self, sid, label, argv, **more):
        pid = 100 + len(self.argv)
        self.argv[pid] = argv
        self.data["sessions"][sid] = {"label": label, "pid": pid, "name": argv[0], "cwd": str(self.path), **more}
        self.put()
        return pid

    def close(self, *sids):
        for sid in sids:
            del self.data["sessions"][sid]
        self.put()

    def calls(self):
        return [json.loads(line) for line in (self.path / "calls").read_text().splitlines()]


@pytest.fixture
def world(tmp_path, monkeypatch):
    for name in ("HERDR_PANE_ID", "REX_BLOCK", "XDG_RUNTIME_DIR"):
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("WADACHI_OPEN", str(tmp_path / "open"))
    return World(tmp_path, monkeypatch)


def save():
    assert main(["open", "--save"]) == 0
    return live.history()


def gone():
    return [a["name"] for a in live.missing(live.snapshot()["open"], live.history())]


def test_snapshot_has_place_and_session(world):
    world.add("s1", "work", ["codex", "resume", U[1], "-m", "constructed", "Invented prompt."])
    world.add("s2", "shell", ["bash"])
    snap = live.snapshot()
    assert snap["server"]["instance"] == "one"
    [agent] = snap["open"]
    assert agent["rex"] == {"session": "s1", "window": "window:s1", "block": "block:s1"}
    assert (agent["harness"], agent["session"], agent["known_by"]) == ("codex", U[1], "command")
    assert agent["flags"] == ["-m", "constructed"]


def test_log_has_a_line_per_change_and_no_prompts(world):
    world.add("s1", "work", ["claude", "--resume", U[1], "--api-key", "constructed-secret", "Invented prompt."])
    save()
    world.data["sessions"]["s1"]["state"] = "working"
    world.put()
    assert len(save()) == 1
    world.add("s2", "other", ["opencode"])
    assert len(save()) == 2
    text = live.log_path().read_text()
    assert "Invented" not in text and "constructed-secret" not in text
    assert live.log_path().stat().st_mode & 0o777 == 0o600


def test_down_is_noted_once_and_never_starts_a_server(world):
    world.add("s1", "work", ["codex", "resume", U[1]])
    save()
    world.put(down=True)
    save()
    rows = save()
    assert [r.get("down") for r in rows] == [None, True]
    world.put(down=False)
    assert len(save()) == 3
    assert all(c[0] == "--autostart=false" for c in world.calls())


def test_an_incomplete_look_is_not_noted(world, capsys):
    world.add("s1", "work", ["codex", "resume", U[1]])
    save()
    world.data["sessions"]["s1"]["broken"] = True
    world.put()
    assert main(["open", "--save"]) == 1
    assert len(live.history()) == 1


def test_no_rex_command_is_an_error_and_not_an_outage(world, monkeypatch):
    monkeypatch.setenv("WADACHI_REX", "/nonexistent/rex")
    assert main(["open", "--save"]) == 2
    assert live.history() == []


def test_rex_restart_then_one_opened_by_hand(world):
    world.add("s1", "a", ["codex", "resume", U[1]])
    world.add("s2", "b", ["codex", "resume", U[2]])
    save()
    world.close("s1", "s2")
    world.put(instance="two")
    save()
    world.add("s3", "b", ["codex", "resume", U[2]])
    save()
    assert gone() == ["a"]
    # and it is still missing after one more restart
    world.close("s3")
    world.put(instance="three")
    save()
    assert sorted(gone()) == ["a", "b"]


def test_closed_on_purpose_is_not_missing(world):
    world.add("s1", "a", ["codex", "resume", U[1]])
    world.add("s2", "b", ["codex", "resume", U[2]])
    save()
    world.close("s1")
    save()
    assert gone() == []
    world.put(instance="two")
    assert gone() == []


def test_a_stopping_server_loses_nothing(world):
    world.add("s1", "a", ["codex", "resume", U[1]])
    save()
    world.close("s1")
    save()
    assert gone() == ["a"]


def test_lost_long_ago_is_forgotten(world):
    world.add("s1", "a", ["codex", "resume", U[1]])
    rows = save()
    assert live.missing([], rows, at=rows[0]["t"] + live.FORGET + 1) == []


def test_reopen(world, capsys):
    world.add("s1", "a", ["codex", "resume", U[1], "-s", "read-only"])
    world.add("s2", "b", ["grok"])
    save()
    world.close("s1", "s2")
    assert main(["open", "--reopen", "a"]) == 0
    assert world.calls()[-1] == ["new", "a", "-c", str(world.path), "--", "codex", "resume", U[1], "-s", "read-only"]
    assert main(["open", "--reopen", "b"]) == 1
    assert main(["open", "--reopen", "nobody"]) == 1


def test_a_line_cut_short_does_not_hide_the_next(world):
    world.add("s1", "a", ["codex", "resume", U[1]])
    save()
    with open(live.log_path(), "a") as f:
        f.write('{"t": 1, "op')
    world.add("s2", "b", ["codex", "resume", U[2]])
    assert len(save()) == 2


def test_ids_the_program_tells_win_over_the_command(world):
    pid = world.add("s1", "a", ["claude", "--resume", U[1]])
    own = Path.home() / ".claude/sessions"
    own.mkdir(parents=True)
    (own / f"{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": U[2]}))
    assert live.snapshot()["open"][0]["session"] == U[2]
    (own / f"{pid}.json").write_text(json.dumps({"pid": 1, "sessionId": U[2]}))   # another process had this file
    assert live.snapshot()["open"][0]["session"] == U[1]


def test_codex_title_counts_only_when_one_thread_has_it(world):
    world.add("s1", "a", ["codex"], title="\u280b Invented | folder")
    index = Path.home() / ".codex/session_index.jsonl"
    index.parent.mkdir()
    index.write_text(json.dumps({"id": U[1], "thread_name": "Invented"}) + "\n")
    assert live.snapshot()["open"][0]["session"] == U[1]
    with open(index, "a") as f:
        f.write(json.dumps({"id": U[2], "thread_name": "Invented"}) + "\n")
    assert live.snapshot()["open"][0]["session"] is None


def test_an_id_inside_a_prompt_is_not_the_session():
    argv = ["codex", f"please resume {U[1]}"]
    assert live.session_of("codex", 1, "block:x", "", argv) == (None, None)
    assert live.kept_flags("codex", ["codex", "--", "-m", "x"]) == []


def test_macos_arguments():
    data = struct.pack("=i", 3) + b"/opt/bin/codex\0\0\0\0codex\0resume\0two words\0HOME=/x\0"
    assert live.parse_procargs(data) == ["codex", "resume", "two words"]
    assert live.parse_procargs(b"") == live.parse_procargs(struct.pack("=i", 9) + b"/x\0x\0") == []


def test_dump_from_rex(world, monkeypatch, capsys, tmp_path):
    world.add("s1", "a", ["codex", "resume", U[1]])
    world.add("s2", "b", ["codex"])
    assert live.rex_sessions() == ({"codex": {U[1]}}, 1)
    assert live.rex_sessions("block:s2") == ({}, 1)
    assert main(["dump", "--harness", "codex", "--from-rex", "--store", str(tmp_path / "store")]) == 1
    out = capsys.readouterr()
    assert out.out == "codex: converted=0 skipped=0 failed=1\n"   # open, but its file is not here
    assert "1 open agent" in out.err
    world.put(down=True)
    assert main(["dump", "--from-rex", "--store", str(tmp_path / "store")]) == 2


def test_self_in_a_rex_block(world, monkeypatch):
    world.add("s1", "a", ["codex", "resume", U[1]])
    monkeypatch.setenv("REX_BLOCK", "block:s1")
    assert dumping.multiplexer_sessions() == {"codex": {U[1]}}
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    monkeypatch.setattr(dumping, "herdr_sessions", lambda pane: {"opencode": {pane}})
    assert dumping.multiplexer_sessions() == {"opencode": {"w1:p1"}}


def test_service_files(monkeypatch):
    monkeypatch.setenv("WADACHI_REX", "/a b/50%$x/rex")
    units = service.files(30, "linux")
    assert sorted(p.name for p in units) == ["wadachi-dump.service", "wadachi-dump.timer", "wadachi-open.service", "wadachi-open.timer"]
    text = next(d for p, d in units.items() if p.name == "wadachi-open.service").decode()
    assert 'Environment="WADACHI_REX=/a b/50%%$x/rex"' in text
    assert f'ExecStart="{sys.executable}" "-m" "wadachi" "open" "--save"' in text
    [(path, data)] = service.files(None, "darwin").items()
    plist = plistlib.loads(data)
    assert path.name == "wadachi.open.plist" and plist["StartInterval"] == 60
    assert plist["ProgramArguments"][1:] == ["-m", "wadachi", "open", "--save"]
    assert plist["EnvironmentVariables"]["WADACHI_REX"] == "/a b/50%$x/rex"


def test_service_dry_run_writes_nothing(world, monkeypatch, capsys):
    monkeypatch.setattr(service, "_run", lambda *a, **k: pytest.fail("ran a command"))
    assert main(["service", "install", "--dry-run"]) == 0
    assert "wadachi" in capsys.readouterr().out
    assert not (Path.home() / ".config").exists() and not (Path.home() / "Library").exists()
