"""Web chat exports. Constructed conversations only."""

import json
import zipfile

import pytest

from wadachi.cli import main
from wadachi.convert import base, web_chat
from wadachi.validate import validate_store

MARKDOWN = """---
title: "Invented: chat"
source: chatgpt
created: 2031-01-02T03:04:00.100Z
messages: 3
---

# Invented: chat

## You

<!-- 2031-01-02T03:04:05.120Z -->

Invented question.

## A heading of the user's own

## ChatGPT

<!-- 2031-01-02T03:04:06Z -->

Invented answer ä.

## You

<!-- 2031-01-02T03:05:00.000Z -->

Second question.
"""
PLACEHOLDER = "[Response describing an invented thing. Full text not accessible.]"


def lines(*rows):
    return "\n".join(json.dumps(r) for r in rows)


def converted(path):
    return [base.convert(web_chat, s) for s in web_chat.sessions([path])]


def test_markdown_export_keeps_every_message_exactly(tmp_path):
    path = tmp_path / "conversation.md"
    path.write_text(MARKDOWN, encoding="utf-8")
    (header, *events), = converted(path)
    assert header["harness"] == {"name": "chatgpt-web"}
    assert header["native_id"] == "created/2031-01-02T03:04:00.100Z"
    assert header["how"] == {"native_id": "inferred:export-created-time"}
    assert header["started_at"] == "2031-01-02T03:04:00.1Z"
    assert [(e["type"], e["data"]["text"], e["t"], e["turn"]) for e in events] == [
        ("prompt", "Invented question.\n\n## A heading of the user's own", "2031-01-02T03:04:05.12Z", 1),
        ("assistant_text", "Invented answer ä.", "2031-01-02T03:04:06Z", 1),
        ("prompt", "Second question.", "2031-01-02T03:05:00Z", 2)]
    data = path.read_bytes()
    assert all(data[int(e["src"][3:]):].startswith(b"## ") for e in events)


def test_a_later_export_of_the_same_chat_is_the_same_session(tmp_path):
    ids = []
    for name, text in (("a.md", MARKDOWN), ("b.md", MARKDOWN.replace("messages: 3", "messages: 4")
                                            + "\n## ChatGPT\n\n<!-- 2031-01-02T03:06:00Z -->\n\nMore.\n")):
        (tmp_path / name).write_text(text, encoding="utf-8")
        ids.append([e["id"] for e in converted(tmp_path / name)[0]])
    assert ids[1][:4] == ids[0] and len(ids[1]) == 5


def test_a_message_count_that_does_not_match_is_an_error(tmp_path):
    path = tmp_path / "conversation.md"
    path.write_text(MARKDOWN.replace("messages: 3", "messages: 4"), encoding="utf-8")
    with pytest.raises(ValueError, match="found 3 messages, but the export says 4"):
        converted(path)


def test_zip_with_snapshot_and_report(tmp_path):
    path = tmp_path / "export.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("conversation.jsonl", lines({"role": "user", "content": "Invented."},
                                               {"role": "assistant", "content": PLACEHOLDER},
                                               {"role": "assistant", "content": "[x](y) is a link, not a placeholder"}))
        z.writestr("export-report.json", json.dumps({"source_platform": "Grok", "source_completeness": "partial"}))
        z.writestr("attachments/old.jsonl", lines({"role": "user", "content": "Another chat."}))
    store = tmp_path / "store"
    assert main(["convert", "web-chat", str(path), "--store", str(store)]) == 0
    assert validate_store(store) == []
    (header, first, second, third), = converted(path)
    assert header["harness"]["name"] == "grok-web"
    assert header["files"]["f1"]["path"].endswith("export.zip/conversation.jsonl")
    assert header["files"]["f1"]["truncated"] is True
    assert set(header["files"]) == {"f1", "f3"}
    assert [u["path"].rsplit("/", 1)[1] for u in header["unread"]] == ["old.jsonl"]
    assert second["data"] == {"text": PLACEHOLDER, "text_truncated": True}
    assert second["how"] == {"data.text_truncated": "inferred:whole-text-in-brackets"}
    assert "text_truncated" not in third["data"]


def test_snapshot_roles_times_and_last_line_without_lf(tmp_path):
    path = tmp_path / "conversation.jsonl"
    path.write_text(lines(
        {"role": "user", "content": "Invented.", "source_time": "2031-01-02T03:04:05+02:00"},
        {"role": "tool_call", "content": "", "tool": "mcp__invented__find", "call_id": "c1", "args": {"q": "x"}},
        {"role": "tool", "content": "Found.", "call_id": "c1"},
        {"role": "assistant", "content": "Perhaps.", "uncertain": True, "source_time": "2031-01-02T03:04:07Z"},
        {"role": "narrator", "content": "Unknown role."}), encoding="utf-8")
    (header, prompt, call, result, unsure, other), = converted(path)
    assert header["harness"]["name"] == "web-chat"
    assert prompt["t"] == "2031-01-02T01:04:05Z"
    assert (call["data"]["kind"], call["data"]["args"]) == ("mcp", {"q": "x"})
    assert result["of"] == call["id"]
    assert "t" not in unsure and unsure["raw"]["source_time"] == "2031-01-02T03:04:07Z"
    assert unsure["data"]["text_truncated"] is True
    assert (other["type"], other["raw"]["content"]) == ("record", "Unknown role.")


@pytest.mark.parametrize("name, text", [("x.jsonl", '{"mapping": {}}'), ("x.md", "# Notes\n"), ("x.json", "[]")])
def test_an_unknown_file_is_named_not_skipped(tmp_path, name, text, capsys):
    (tmp_path / name).write_text(text)
    assert main(["convert", "web-chat", str(tmp_path / name), "--store", str(tmp_path / "s")]) == 1
    assert "no conversation in a known form" in capsys.readouterr().err


def test_unseen_text_and_gaps_make_the_source_incomplete(tmp_path):
    question, answer = {"role": "user", "content": "Invented."}, {"role": "assistant", "content": "Invented answer."}
    for name, row in (("empty", {"role": "assistant", "content": "", "uncertain": True}),
                      ("gap", answer | {"gap_before": "some earlier messages"}), ("whole", answer)):
        path = tmp_path / f"{name}.jsonl"
        path.write_text(lines(question, row), encoding="utf-8")
        header, _, reply = converted(path)[0]
        assert header["files"]["f1"].get("truncated", False) is (name != "whole")
        assert reply["data"].get("text_truncated", False) is (name == "empty")


def test_an_answer_cut_short_keeps_everything_before_the_cut(tmp_path):
    path = tmp_path / "answer.txt"
    path.write_text('Here you go:\n```jsonl\n{"role":"user","content":"a"}\r\n{"role":"assistant","content":"b"}\n{"role":"user","cont')
    header, *events = converted(path)[0]
    assert [e["type"] for e in events] == ["record", "record", "prompt", "assistant_text", "record"]
    assert events[-1]["raw"] == {"unparsed": '{"role":"user","cont'}
    assert header["files"]["f1"]["truncated"] is True


def test_remarks_around_whole_messages_are_not_a_cut(tmp_path):
    path = tmp_path / "answer.md"
    path.write_text('```json\n{"role":"user","content":"a"}\n```\nDone!\n')
    assert "truncated" not in converted(path)[0][0]["files"]["f1"]


def test_an_array_of_messages_is_read_too(tmp_path):
    path = tmp_path / "conversation.json"
    path.write_text(json.dumps([{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}], indent=2))
    assert main(["convert", "web-chat", str(path), "--store", str(tmp_path / "s")]) == 0
    assert validate_store(tmp_path / "s") == []
    assert [e["src"] for e in converted(path)[0][1:]] == ["f1:0#/0", "f1:0#/1"]


@pytest.mark.parametrize("end, cut", [({"count": 1, "complete": True}, False), ({"count": 5, "complete": True}, True),
                                      ({"count": 1, "complete": False}, True)])
def test_the_end_line_tells_a_cut(tmp_path, end, cut):
    path = tmp_path / "conversation.jsonl"
    path.write_text(lines({"role": "user", "content": "a"}, {"role": "end", "content": ""} | end))
    header, prompt, record = converted(path)[0]
    assert header["files"]["f1"].get("truncated", False) is cut and record["type"] == "record"
