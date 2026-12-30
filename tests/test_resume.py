"""Continuing sessions. Constructed sessions and the repository's examples only."""

import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

from wadachi import dumps
from wadachi.cli import main
from wadachi.convert import base, claude_code, codex, web_chat
from wadachi.resume import ResumeError, build, find, resume

EXAMPLES = Path(__file__).resolve().parent.parent / "examples/store"
SID = "s_e6468e8dce041668"


@pytest.fixture
def homes(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("GROK_HOME", str(tmp_path / "grok"))
    monkeypatch.delenv("PI_CODING_AGENT_SESSION_DIR", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))  # no installed CLI is asked for its version
    (tmp_path / "work").mkdir()
    return tmp_path


def rows(root, pattern):
    path, = root.rglob(pattern)
    assert path.stat().st_mode & 0o077 == 0
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def chat(tmp_path, *messages, name="conversation.jsonl"):
    path = tmp_path / name
    path.write_text("".join(json.dumps({"role": r, "content": c}) + "\n" for r, c in messages), encoding="utf-8")
    return path


def test_view_masks_secrets_and_counts_what_it_leaves_out():
    view = build(EXAMPLES / "sessions" / f"{SID}.jsonl")
    text = json.dumps([(i.text, i.result) for i in view.items])
    assert "[masked]" in text
    assert view.left_out["observation"] == 2 and view.left_out["permission"] == 2
    assert view.items[0].text.startswith("[wadachi] This conversation continues from claude-code")


def test_noise_is_left_out_and_a_bad_mask_stops_everything(tmp_path):
    store = tmp_path / "store"
    shutil.copytree(EXAMPLES, store)
    session = store / "sessions" / f"{SID}.jsonl"
    prompt = next(e for e in map(json.loads, session.read_text().splitlines()) if e["type"] == "prompt")
    row = {"on": prompt["id"], "layer": "noise", "v": True, "by": {"kind": "human", "ref": "x"}, "origin": "human"}
    (store / "annotations/noise").mkdir()
    (store / "annotations/noise" / f"{SID}.jsonl").write_text(dumps(row) + "\n")
    view = build(session)
    assert view.left_out["noise"] == 1 and prompt["data"]["text"] not in [i.text for i in view.items]
    row |= {"layer": "secrets", "v": ["/data/nowhere"]}
    (store / "annotations/secrets" / f"{SID}.jsonl").write_text(dumps(row) + "\n")
    (store / "annotations/noise" / f"{SID}.jsonl").unlink()
    with pytest.raises(ResumeError, match="which is not there"):
        build(session)


def test_an_exported_chat_goes_straight_to_claude_code(homes, capsys):
    path = chat(homes, ("user", "Invented question."), ("assistant", "[Response about an invented thing.]"),
                ("user", "And then?"), ("assistant", "Invented answer."))
    assert main(["resume", str(path), "--to", "claude-code", "--cwd", str(homes / "work"), "--store", str(homes / "store")]) == 0
    out = capsys.readouterr()
    lines = rows(homes / "claude", "*.jsonl")
    sid = lines[0]["sessionId"]
    assert out.out == f"cd {homes / 'work'} && claude --resume {sid}\n"
    messages = [r for r in lines if r["type"] in ("user", "assistant")]
    assert [m["parentUuid"] for m in messages] == [None] + [m["uuid"] for m in messages[:-1]]
    assert "known to be incomplete" in messages[0]["message"]["content"]
    assert messages[2]["message"]["content"][0]["text"].startswith("[wadachi: the full original reply is not in the record.")
    assert messages[4]["message"]["content"] == [{"type": "text", "text": "Invented answer."}]
    assert lines[-1] == {"type": "custom-title", "customTitle": "Invented question.", "sessionId": sid}


def test_a_note_about_a_lost_reply_is_carried_as_a_note(homes):
    path = homes / "conversation.jsonl"
    path.write_text('{"role":"user","content":"Q"}\n{"role":"assistant","content":"","uncertain":true,"note":"It named file x."}\n')
    view, _ = resume(str(path), "text", homes / "store", homes / "work")
    assert view.items[2].text == ("[wadachi: the full original reply is not in the record.]\n"
                                  "[The exporting model's note about it, not a quote:]\nIt named file x.")


def test_every_run_makes_a_new_session(homes):
    session = EXAMPLES / "sessions" / f"{SID}.jsonl"
    commands = [resume(str(session), "claude-code", homes / "store", homes / "work")[1] for _ in range(2)]
    assert commands[0] != commands[1]
    assert len(list((homes / "claude").rglob("*.jsonl"))) == 2


def test_tool_calls_and_results_are_paired(homes):
    resume(SID, "claude-code", EXAMPLES, homes / "work")
    messages = [r["message"] for r in rows(homes / "claude", "*.jsonl") if "message" in r]
    pairs = 0
    for before, after in zip(messages, messages[1:]):
        used = [b["id"] for b in before["content"] if isinstance(b, dict) and b["type"] == "tool_use"]
        if used:
            assert [b["tool_use_id"] for b in after["content"]] == used
            pairs += len(used)
    assert pairs == 7


@pytest.mark.parametrize("target, converter, home", [("claude-code", claude_code, "claude"), ("codex", codex, "codex")])
def test_the_new_session_reads_back_the_same(homes, target, converter, home):
    view, _ = resume(SID, target, EXAMPLES, homes / "work")
    path, = (homes / home).rglob("*.jsonl")
    session, = base.sessions(converter, [path])
    events = base.convert(converter, session)[1:]
    said = [e["data"]["text"] for e in events if e["type"] in ("prompt", "steer", "assistant_text")]
    assert said == [i.text for i in view.items if i.kind != "call"]
    assert sum(e["type"] == "tool_call" for e in events) == sum(i.kind == "call" for i in view.items)


def test_codex_names_the_configured_provider(homes):
    (homes / "codex").mkdir()
    (homes / "codex/config.toml").write_text('model = "m"\nmodel_provider = "invented"\n[model_providers.invented]\nname = "x"\n')
    resume(SID, "codex", EXAMPLES, homes / "work")
    assert rows(homes / "codex", "rollout-*.jsonl")[0]["payload"]["model_provider"] == "invented"


def test_grok_needs_a_model(homes):
    with pytest.raises(ResumeError, match="--model"):
        resume(SID, "grok", EXAMPLES, homes / "work")
    (homes / "grok").mkdir()
    (homes / "grok/config.toml").write_text('[ui]\ndefault = "no"\n[models]\ndefault = "invented"\n')
    _, command = resume(SID, "grok", EXAMPLES, homes / "work")
    summary, = (homes / "grok").rglob("summary.json")
    assert json.loads(summary.read_text())["current_model_id"] == "invented"
    assert summary.parent.name == command[-1]
    assert [r["type"] for r in rows(homes / "grok", "chat_history.jsonl")][:4] == ["user", "user", "assistant", "assistant"]


def test_opencode_imports_through_its_own_command(homes):
    (homes / "bin").mkdir()
    stub = homes / "bin/opencode"
    stub.write_text(f"#!{sys.executable}\nimport json,sys\nif sys.argv[1]=='import':\n"
                    f" d=json.load(open(sys.argv[2])); json.dump(d,open({str(homes / 'got.json')!r},'w')); print(d['info']['id'])\n"
                    "else: print('1.2.3')\n")
    stub.chmod(0o755)
    _, command = resume(SID, "opencode", EXAMPLES, homes / "work", model="p/m")
    got = json.loads((homes / "got.json").read_text())
    assert command == ["opencode", "--session", got["info"]["id"]]
    assert got["info"]["version"] == "1.2.3"
    for message in got["messages"]:
        kinds = [p["type"] for p in message["parts"]]
        assert kinds == sorted(kinds)  # text never follows a tool part in one message
    with pytest.raises(ResumeError, match="provider/model"):
        resume(SID, "opencode", EXAMPLES, homes / "work", model="m")


def fields(data):
    """A protocol buffer message as {field: [values]}."""
    out, i = {}, 0

    def varint(i):
        n = shift = 0
        while True:
            n |= (data[i] & 127) << shift
            shift, i = shift + 7, i + 1
            if data[i - 1] < 128:
                return n, i

    while i < len(data):
        key, i = varint(i)
        value, i = varint(i)
        if key & 7 == 2:
            value, i = data[i:i + value], i + value
        out.setdefault(key >> 3, []).append(value)
    return out


def test_agy_gets_a_conversation_of_its_own_form(homes, monkeypatch):
    monkeypatch.setenv("WADACHI_ANTIGRAVITY_HOME", str(homes / "agy"))
    view, command = resume(SID, "agy", EXAMPLES, homes / "work")
    path = homes / "agy/conversations" / f"{command[-1]}.db"
    assert path.stat().st_mode & 0o077 == 0
    db = sqlite3.connect(path)
    steps = db.execute("select idx, step_type, status, step_payload from steps order by idx").fetchall()
    calls = sum(i.kind == "call" for i in view.items)
    assert len(steps) == len(view.items) + calls and [s[0] for s in steps] == list(range(len(steps)))
    said = []
    for _, kind, status, payload in steps:
        message = fields(payload)
        assert message[1] == [kind] and message[4] == [status] == [3]
        body = fields(message[{14: 19, 15: 20, 132: 140}[kind]][0])
        if kind == 14:
            said.append(body[2][0].decode())
        elif kind == 15 and 1 in body:
            said.append(body[1][0].decode())
    assert said == [i.text for i in view.items if i.kind != "call"]
    # The next one is written beside it: its schema is the known one.
    assert resume(SID, "agy", EXAMPLES, homes / "work")[1][0:2] == ["agy", "--conversation"]


def test_agy_with_another_database_form_reads_text(homes, monkeypatch):
    monkeypatch.setenv("WADACHI_ANTIGRAVITY_HOME", str(homes / "agy"))
    (homes / "agy/conversations").mkdir(parents=True)
    db = sqlite3.connect(homes / "agy/conversations/x.db")
    db.execute("create table steps (another text)")
    db.close()
    path = chat(homes, ("user", "Invented question."))
    _, command = resume(str(path), "agy", homes / "store", homes / "work")
    file, = (homes / "store/handoff").iterdir()
    assert str(file) in command[-1] and file.stat().st_mode & 0o077 == 0
    assert "Invented question." in file.read_text()
    assert len(list((homes / "agy/conversations").iterdir())) == 1


def test_pi_session_is_one_branch_with_the_configured_model(homes, monkeypatch):
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(homes / "pi"))
    (homes / "pi").mkdir()
    (homes / "pi/settings.json").write_text('{"defaultProvider": "p", "defaultModel": "m"}')
    view, command = resume(SID, "pi", EXAMPLES, homes / "work")
    header, *entries = rows(homes / "pi", "*.jsonl")
    assert command == ["pi", "--session", header["id"]] and header["cwd"] == str(homes / "work")
    assert [e["parentId"] for e in entries] == [None] + [e["id"] for e in entries[:-1]]
    said = [m["content"][0]["text"] for m in (e.get("message", {}) for e in entries)
            if m.get("role") in ("user", "assistant") and m["content"][0]["type"] == "text"]
    assert said == [i.text for i in view.items if i.kind != "call"]
    used = [c["id"] for e in entries if e["type"] == "message" for c in e["message"]["content"] if c["type"] == "toolCall"]
    assert [e["message"]["toolCallId"] for e in entries if e.get("message", {}).get("role") == "toolResult"] == used
    change = next(e for e in entries if e["type"] == "model_change")
    assert (change["provider"], change["modelId"]) == ("p", "m")


def test_pi_durable_and_roam_say_what_they_need(homes, monkeypatch):
    with pytest.raises(ResumeError, match="node is not installed"):
        resume(SID, "pi-durable", copied(homes), homes / "work")
    assert not list((homes / "store/handoff").iterdir())
    with pytest.raises(ResumeError, match="--into"):
        resume(SID, "pi-roam", EXAMPLES, homes / "work")
    session = homes / "store.sqlite"
    session.write_bytes(b"")
    (homes / "store.sqlite-wal").write_bytes(b"")
    with pytest.raises(ResumeError, match="is running"):
        resume(SID, "pi-roam", EXAMPLES, homes / "work", into=str(session))


def copied(homes):
    shutil.copytree(EXAMPLES, homes / "store")
    return homes / "store"


@pytest.mark.skipif("WADACHI_PI_PROJECT" not in os.environ, reason="needs a folder with @earendil-works/pi-durable installed")
def test_pi_durable_takes_the_conversation(tmp_path):
    shutil.copytree(EXAMPLES, tmp_path / "store")
    view, out = resume(SID, "pi-durable", tmp_path / "store", Path(os.environ["WADACHI_PI_PROJECT"]), model="p/m")
    db = sqlite3.connect(out.strip())
    table, = [n for (n,) in db.execute("select name from sqlite_master where type = 'table'") if n.endswith("entries")]
    assert db.execute(f'select count(*) from "{table}"').fetchone()[0] >= len(view.items)


def test_text_with_only_the_last_turns(homes, capsys):
    path = chat(homes, ("user", "First."), ("assistant", "One."), ("user", "Second."), ("assistant", "Two."))
    assert main(["resume", str(path), "--to", "text", "--turns", "1", "--store", str(homes / "store")]) == 0
    out = capsys.readouterr().out
    assert "First." not in out and "One." not in out and "Second." in out and "Two." in out
    assert "Turns 1 to 1 are left out" in out and "\nt1 h6\n" in out


def test_long_tool_output_is_cut_with_a_pointer():
    view = build(EXAMPLES / "sessions" / f"{SID}.jsonl", tool_chars=10)
    assert any("characters left out, see event e_" in i.result for i in view.items)


def test_finding_a_session(tmp_path):
    assert find(SID[:8], EXAMPLES).name == f"{SID}.jsonl"
    for name in ("s_", "s_ffff", "../x", str(tmp_path / "missing")):
        with pytest.raises(ResumeError):
            find(name, EXAMPLES)


def test_a_store_inside_git_is_refused_for_a_new_chat(tmp_path):
    (tmp_path / "repo/.git").mkdir(parents=True)
    (tmp_path / "repo/.git/HEAD").write_text("x")
    path = chat(tmp_path, ("user", "Invented."))
    with pytest.raises(ValueError, match="git working tree"):
        find(str(path), tmp_path / "repo/store")
    assert web_chat.HARNESS == "web-chat"


def test_note_locates_the_record_without_a_local_path(monkeypatch):
    monkeypatch.setattr("socket.gethostname", lambda: "workstation")
    note = build(EXAMPLES / "sessions" / f"{SID}.jsonl").items[0].text
    assert f"Full record on workstation: {SID}" in note
    assert str(EXAMPLES) not in note
