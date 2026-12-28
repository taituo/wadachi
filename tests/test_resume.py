"""Continuing sessions. Constructed sessions and the repository's examples only."""

import json
import shutil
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


def test_agy_gets_a_private_file_to_read(homes):
    path = chat(homes, ("user", "Invented question."))
    _, command = resume(str(path), "agy", homes / "store", homes / "work")
    file, = (homes / "store/handoff").iterdir()
    assert str(file) in command[-1] and file.stat().st_mode & 0o077 == 0
    assert "Invented question." in file.read_text()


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
