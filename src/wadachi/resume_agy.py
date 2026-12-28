"""Antigravity CLI as a target of `wadachi resume`.

agy keeps a conversation as a SQLite database whose steps are protocol buffers
without a published schema. The few fields written here were read from
conversations agy 1.6.4 made itself; the notes are in docs/resume.md. When the
database of this machine's own conversations looks different, agy is asked to
read the conversation as text instead.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from pathlib import Path

from .resume import Item, View, _args_text, _ms, _object, _runs, _timed, _tool_name, _write, to_text

SCHEMA = (
    "CREATE TABLE `trajectory_meta` (`trajectory_id` text,`cascade_id` text,`trajectory_type` integer,`source` integer,"
    "PRIMARY KEY (`trajectory_id`))",
    "CREATE TABLE `steps` (`idx` integer,`step_type` integer NOT NULL DEFAULT 0,`status` integer NOT NULL DEFAULT 0,"
    "`has_subtrajectory` numeric NOT NULL DEFAULT false,`metadata` blob,`error_details` blob,`permissions` blob,"
    "`task_details` blob,`render_info` blob,`step_payload` blob,`step_format` integer NOT NULL DEFAULT 0,PRIMARY KEY (`idx`))",
    "CREATE INDEX `idx_steps_status` ON `steps`(`status`)",
    "CREATE INDEX `idx_steps_step_type` ON `steps`(`step_type`)",
    "CREATE TABLE `gen_metadata` (`idx` integer,`data` blob,`size` integer NOT NULL DEFAULT 0,PRIMARY KEY (`idx`))",
    "CREATE TABLE `executor_metadata` (`idx` integer,`data` blob,PRIMARY KEY (`idx`))",
    "CREATE TABLE `parent_references` (`idx` integer,`data` blob,PRIMARY KEY (`idx`))",
    'CREATE TABLE `trajectory_metadata_blob` (`id` text DEFAULT "main",`data` blob,PRIMARY KEY (`id`))',
    "CREATE TABLE `battle_mode_infos` (`idx` integer,`data` blob,PRIMARY KEY (`idx`))",
)
USER, MODEL, TOOL = 14, 15, 132  # step types
DONE = 3


def _varint(n: int) -> bytes:
    out = b""
    while n > 127:
        out += bytes([n & 127 | 128])
        n >>= 7
    return out + bytes([n])


def pb(*fields: tuple[int, int | str | bytes]) -> bytes:
    """A protocol buffer message of integer and length-delimited fields."""
    out = b""
    for number, value in fields:
        if isinstance(value, int):
            out += _varint(number << 3) + _varint(value)
        else:
            data = value.encode() if isinstance(value, str) else value
            out += _varint(number << 3 | 2) + _varint(len(data)) + data
    return out


def _known(conversations: Path) -> bool:
    """Whether agy's newest conversation here has the database this module writes. Only its schema is read."""
    newest = max(conversations.glob("*.db"), key=lambda p: p.stat().st_mtime, default=None)
    if newest is None:
        return True
    try:
        db = sqlite3.connect(newest.absolute().as_uri() + "?mode=ro", uri=True)
        try:
            found = {sql for (sql,) in db.execute("select sql from sqlite_master where sql is not null")}
            return found == set(SCHEMA) and db.execute("pragma user_version").fetchone() == (1,)
        finally:
            db.close()
    except sqlite3.Error:
        return False


def _steps(view: View):
    """(type, source, time, extra metadata, body) of every step, in order."""
    def call(i: Item) -> bytes:
        return pb((1, i.call_id), (2, _tool_name(i.tool)), (3, json.dumps(_object(i.args), ensure_ascii=False)))

    for run in _runs(_timed(view)):
        item, t = run[0]
        if item.kind == "user":
            yield USER, 4, t, (), (19, pb((2, item.text), (3, pb((1, item.text)))))
        elif item.kind == "assistant":
            yield MODEL, 2, t, (), (20, pb((1, item.text), (8, item.text)))
        else:
            for i, at in run:  # agy itself writes one call per step, and its result as the next one
                args = [(1, pb((1, k), (2, _args_text(v)))) for k, v in _object(i.args).items()]
                yield MODEL, 2, at, (), (20, pb((7, call(i))))
                yield TOOL, 2, at, ((4, call(i)),), (140, pb(*args, (2, pb((1, i.result)))))


def to_agy(view: View, cwd: Path, model: str | None, store: Path) -> list[str]:
    from .convert.antigravity import home

    chosen = ["--model", model] if model else []
    conversations = home() / "conversations"
    if not _known(conversations):
        file = (store / "handoff" / f"{view.header['id']}-{uuid.uuid4().hex[:8]}.md").absolute()
        _write(file, to_text(view))
        return ["agy", *chosen, "--add-dir", str(file.parent), "--prompt-interactive",
                f"Read {file} in full: it is our conversation so far, carried over by wadachi. Then say in one sentence"
                " where we were, and wait for my next message."]

    trajectory, conversation, execution = (str(uuid.uuid4()) for _ in range(3))
    path = conversations / f"{conversation}.db"
    _write(path, "")  # claims the name, private from the start
    db = sqlite3.connect(path)
    try:
        for sql in SCHEMA:
            db.execute(sql)
        db.execute("pragma user_version = 1")
        db.execute("insert into trajectory_meta values (?, ?, 4, 17)", (trajectory, conversation))
        first = None
        for n, (kind, source, t, extra, body) in enumerate(_steps(view)):
            at = pb((1, _ms(t) // 1000))
            first = first or at
            place = pb((1, trajectory), *([(2, n)] if n else []), (4, conversation))
            meta = pb((1, at), (3, source), *extra, (12, execution), (20, place))
            db.execute("insert into steps (idx, step_type, status, metadata, step_payload) values (?, ?, ?, ?, ?)",
                       (n, kind, DONE, meta, pb((1, kind), (4, DONE), (5, meta), body)))
        where = cwd.as_uri()
        db.execute("insert into trajectory_metadata_blob values ('main', ?)",
                   (pb((1, pb((1, where))), (2, first), (6, conversation), (7, where), (18, "default-cli-project")),))
        db.commit()
    except BaseException:
        db.close()
        os.unlink(path)
        raise
    db.close()
    return ["agy", *chosen, "--conversation", conversation]
