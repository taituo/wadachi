"""Web chat exports: ChatGPT, Grok, Claude and other browser chats. Facts are in adapters/web-chat.md.

Two shapes are read, alone or inside a zip:

- a Markdown export with front matter and one timestamped heading per message
- a JSONL snapshot, {"role", "content"} per line, that a chat model wrote
"""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from pathlib import Path

from . import base

HARNESS = "web-chat"
MARKDOWN = "web-chat-markdown"
SNAPSHOT = "web-chat-snapshot-jsonl"
SOURCE_FORMAT = SNAPSHOT
CONVERTER = {"name": "wadachi-web-chat", "version": "0.1.0"}
KINDS: dict = {}  # platforms' tool names are not measured: mcp__* is mcp, anything else other
REPORT_KEY = "f3"  # f2 stays reserved for a hook log
MAX_UNPACKED = 1 << 30

HEADING = re.compile(rb"^## ([^\n]{1,60})\n\n<!-- (\d{4}-\d\d-\d\dT[^\s>]+) -->\n\n", re.M)
# A model that no longer sees a reply writes a description of it in brackets instead.
PLACEHOLDER = re.compile(r"\[[^\[\]\n]{10,}\]")


def discover():
    return iter(())  # exports have no fixed place: name the file


def native_id(records):
    return None  # set per input in sessions()


def _scalar(value: str):
    value = value.strip()
    if value.startswith('"'):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def _front_matter(data: bytes) -> dict | None:
    if not data.startswith(b"---\n"):
        return None
    head, found, _ = data[4:].partition(b"\n---\n")
    if not found:
        return None
    pairs = (line.partition(":") for line in head.decode("utf-8", "replace").splitlines())
    return {k.strip(): _scalar(v) for k, colon, v in pairs if colon}


def read_markdown(data: bytes, name: str) -> base.Snapshot:
    """One record per timestamped heading, at the heading's byte offset."""
    marks = list(HEADING.finditer(data))
    records = []
    for i, mark in enumerate(marks):
        last = i + 1 == len(marks)
        body = data[mark.end():len(data) if last else marks[i + 1].start()]
        # The blank line before the next heading is the export's, not the message's.
        body = body.removesuffix(b"\n") if last else body.removesuffix(b"\n\n")
        records.append((mark.start(), {"speaker": mark[1].decode("utf-8", "surrogateescape"), "time": mark[2].decode(),
                                       "text": body.decode("utf-8", "surrogateescape")}))
    claimed = (_front_matter(data) or {}).get("messages")
    if not records or (claimed is not None and claimed != str(len(records))):
        raise ValueError(f"{name}: found {len(records)} messages, but the export says {claimed or 'nothing'}")
    return base.Snapshot(data, records)


def _message(value) -> bool:
    return isinstance(value, dict) and isinstance(value.get("role"), str) and "content" in value


def _array(data: bytes) -> list | None:
    """The messages, when a model wrote one JSON array instead of lines."""
    try:
        value = json.loads(data)
    except ValueError:
        return None
    return value if isinstance(value, list) and value and all(_message(v) for v in value) else None


def read_snapshot(data: bytes, name: str) -> base.Snapshot:
    """What a model answered, as it is: often there is no second try, so nothing is refused for its form.

    A last line without LF is still a message. Whatever is not a message, such as a code fence, a remark or a line cut
    short, is kept as {"unparsed": text}.
    """
    array = _array(data)
    if array is not None:
        return base.Snapshot(data, [(f"0#/{i}", rec) for i, rec in enumerate(array)])
    records, offset = [], 0
    for line in data.split(b"\n"):
        if line.strip():
            try:
                rec = json.loads(line)
            except ValueError:
                rec = None
            if not _message(rec):
                rec = {"unparsed": line.decode("utf-8", "surrogateescape").rstrip("\r")}
            records.append((offset, rec))
        offset += len(line) + 1
    return base.Snapshot(data, records)


def _cut(records) -> bool:
    """Whether the answer itself shows that messages are missing from it."""
    messages = [r for _, r in records if "unparsed" not in r and r["role"] != "end"]
    end = next((r for _, r in records if r.get("role") == "end"), None)
    if end is not None and (end.get("complete") is False or end.get("count", len(messages)) != len(messages)):
        return True
    return any(_incomplete(r) or "gap_before" in r or "gap_after" in r or r.get("unparsed", "").lstrip().startswith("{")
               for _, r in records)


def _format(name: str, data: bytes) -> str | None:
    if name.endswith(".md") and _front_matter(data) and HEADING.search(data):
        return MARKDOWN
    if name.endswith((".jsonl", ".txt", ".json", ".md")):
        # A remark or a code fence may come before the first message.
        if _array(data) is not None:
            return SNAPSHOT
        for line in data.splitlines()[:50]:
            try:
                if _message(json.loads(line)):
                    return SNAPSHOT
            except ValueError:
                continue
    return None


def _files(path: Path) -> dict[Path, bytes]:
    """The file itself, or a zip's members under virtual paths: chat.zip/conversation.md."""
    if not zipfile.is_zipfile(path):
        return {path: path.read_bytes()}
    with zipfile.ZipFile(path) as archive:
        members = [m for m in archive.infolist() if not m.is_dir()]
        if sum(m.file_size for m in members) > MAX_UNPACKED:
            raise ValueError(f"{path}: unpacks to more than 1 GiB")
        return {path / m.filename: archive.read(m) for m in members}


def _platform(value) -> str | None:
    name = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") if isinstance(value, str) else ""
    return f"{name}-web" if name else None  # "grok" alone would be the Grok CLI


def sessions(paths):
    if not paths:
        raise ValueError("name the exported file: wadachi convert web-chat FILE --store DIR")
    for path in paths:
        files = _files(Path(path))
        found = {p: fmt for p, data in files.items()
                 if "attachments" not in p.relative_to(path).parts and (fmt := _format(p.name, data))}
        if not found:
            raise ValueError(f"{path}: no conversation in a known form (see adapters/web-chat.md)")
        reports = [p for p in files if p.name == "export-report.json"]
        for p, fmt in found.items():
            yield _session(p, fmt, files, reports, set(found))


def _session(p, fmt, files, reports, found):
    data = files[p]
    header, extra, harness, partial = {}, [], None, False
    if fmt == MARKDOWN:
        snapshot, front = read_markdown(data, str(p)), _front_matter(data)
        harness = _platform(front.get("source"))
        raw = {"export": front}
        header.update({"started_at": t["t"]} if (t := base.source_time(front.get("created"), {}, "created")) else {})
        # Stable across later exports of the same, longer conversation.
        nid, rule = (f"created/{front['created']}", "inferred:export-created-time") if front.get("created") else (None, None)
    else:
        snapshot, raw = read_snapshot(data, str(p)), {}
        nid, rule = f"sha256/{hashlib.sha256(data).hexdigest()}", "inferred:snapshot-hash"
        partial = _cut(snapshot.records)
        report = next((r for r in reports if r.parent == p.parent), None)
        if report is not None:
            value = json.loads(files[report])
            if isinstance(value, dict):
                harness = _platform(value.get("source_platform"))
                partial = partial or value.get("source_completeness") == "partial"
                raw["export_report"] = value
            extra.append(base.Source(REPORT_KEY, report, "aux", "web-chat-export-report-json", events=False,
                                     reader=lambda unused, s=base.Snapshot(files[report], []): s))
    if raw:
        header["raw"] = raw
    if rule:
        header["how"] = {"native_id": rule}
    main = base.Source("f1", p, "record", fmt, reader=lambda unused: snapshot, truncated=partial)
    read = found | {s.path for s in extra}
    unread = {q: d for q, d in files.items() if q not in read}
    return base.SessionInput([main, *extra], native_id=nid, header=header, harness=harness,
                             unread=list(unread), unread_data=unread)


def _incomplete(rec) -> str | None:
    """Why a snapshot's reply is known not to be the original text, if it is."""
    if rec.get("uncertain") is True:
        return "inferred:marked-uncertain"
    text = rec.get("content")
    if rec.get("role") == "assistant" and isinstance(text, str) and PLACEHOLDER.fullmatch(text.strip()):
        return "inferred:whole-text-in-brackets"
    return None


ROLES = {"user": ("prompt", "human"), "assistant": ("assistant_text", "agent"), "system": ("context", "harness"),
         "tool_call": ("tool_call", "agent"), "tool": ("tool_result", "tool")}


def map_record(position, rec):
    if "speaker" in rec:
        role = "user" if rec["speaker"] == "You" else "assistant"
        typ, actor = ROLES[role]
        raw = {"speaker": rec["speaker"]}
        return [{"pos": str(position), "type": typ, "actor": actor, "data": {"text": rec["text"]},
                 **base.source_time(rec["time"], raw, "time"), "raw": raw}]
    if rec.get("role") not in ROLES:
        return []  # kept whole as a record event
    typ, actor = ROLES[rec["role"]]
    raw = {k: v for k, v in rec.items() if k != "role"}
    data, how, event = {}, {}, {}
    if typ == "context":
        data["role"] = "system"
    if typ in ("tool_call", "tool_result"):
        tool = rec.get("tool")
        data["kind"] = "mcp" if isinstance(tool, str) and tool.startswith("mcp__") else "other"
        for name in ("tool", "call_id"):
            if isinstance(rec.get(name), str):
                data[name] = raw.pop(name)
        if typ == "tool_call" and "args" in raw:
            data["args"] = raw.pop("args")
        if typ == "tool_result" and "call_id" in data:
            event["of_call"] = data["call_id"]
    if typ != "tool_call" and isinstance(rec.get("content"), str):
        data["text"] = raw.pop("content")
        if reason := _incomplete(rec):
            data["text_truncated"], how["data.text_truncated"] = True, reason
    # source_time is a time the chat showed; an estimate stays in raw.
    if rec.get("uncertain") is not True and "source_time" in raw:
        event.update(base.source_time(raw.pop("source_time"), raw, "source_time"))
    event |= {"pos": str(position), "type": typ, "actor": actor, "data": data}
    return [event | ({"how": how} if how else {}) | ({"raw": raw} if raw else {})]
