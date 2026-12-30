import json
import subprocess

from wadachi.cli import main


def test_partial_report(tmp_path, monkeypatch, capsys):
    (tmp_path / "sessions").mkdir()
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    calls = []

    def fake(args, **kwargs):
        calls.append(args)
        response = ["session:abc", "block:def", "", "private malformed response", ""][len(calls)-1]
        return subprocess.CompletedProcess(args, 0, stdout=response)

    monkeypatch.setattr(subprocess, "run", fake)
    assert main(["activity", "--store", str(tmp_path), "--peer", "other", "--json"]) == 1
    output = capsys.readouterr().out
    assert "private" not in output
    report = json.loads(output)
    assert report["hosts"]["local"]["harnesses"] == {}
    assert report["hosts"]["other"]["unavailable"]
    assert calls[-1][-5:] == ["block", "close", "-s", "session:abc", "block:def"]
    assert report["since"] in calls[0] and report["until"] in calls[0]
