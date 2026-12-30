"""Read a single native session without writing a store or an index."""

import hashlib
import json
import math
import sqlite3
import sys
import time
from pathlib import Path
from contextlib import closing, nullcontext

from . import search
from .convert import REGISTRY, base, opencode
from .dump import default_store
from .ids import event_id, session_id


def sources(name):
    if name != "opencode":
        yield from REGISTRY[name].discover()
        return
    for path in opencode.databases():
        with closing(opencode._connect(path)) as db:
            for native, updated in db.execute("SELECT id,time_updated FROM session"):
                yield base.DiscoveredSession(native, path, 0, updated=updated * 1_000_000)


def recent(harness, limit):
    rows = []
    for name in (harness,) if harness else search.HARNESS:
        for source in sources(name):
            if source.native_id:
                updated = source.updated or source.path.stat().st_mtime_ns
                rows.append((updated, name, session_id(name, source.native_id)))
    for updated, name, sid in sorted(rows, reverse=True)[:limit]:
        print(json.dumps(dict(session=sid, harness=name, updated_ns=updated)))
    return 0


def resolve(target, harness):
    matches = []
    for name in (harness,) if harness else search.HARNESS:
        for source in sources(name):
            if source.native_id:
                sid = session_id(name, source.native_id)
                if target in (sid, source.native_id):
                    matches.append((name, source, sid))
    if len(matches) != 1:
        raise search.SearchError("expected one native session, found " + str(len(matches)))
    return matches[0]


def hidden(store, sid):
    layers = []
    for name in ("noise", "secrets"):
        folder = store / "annotations" / name
        found = []
        for suffix in (".jsonl", ".jsonl.zst"):
            path = folder / (sid + suffix)
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            found.append(path)
        if len(found) > 1:
            raise search.SearchError("ambiguous annotation files")
        layers.extend(found)
    return search.hidden_events(layers)


def changes(adapter, records, native, sid, store, previous, tail, text):
    if adapter.native_id(records) != native:
        raise search.SearchError("native session changed")
    mapper = adapter.prepare(records)
    excluded = hidden(store, sid)
    current, pending = {}, []
    turn = 0
    for offset, row in records:
        for event in mapper.map_record(offset, row) or ():
            kind = event["type"]
            turn += kind == "prompt"
            if kind not in search.KINDS + ("interrupt", "error", "subagent_start"):
                continue
            eid = event_id(sid, "f1:" + str(event["pos"]))
            digest = hashlib.blake2s(repr((kind, event["data"])).encode()).digest()
            current[eid] = digest
            if sid in excluded or eid in excluded or (previous and previous.get(eid) == digest):
                continue
            item = dict(session=sid, event=eid, turn=turn, type=kind,
                        action="update" if previous and eid in previous else "add")
            pending.append((item, event))
    if previous is None:
        pending = pending[-tail:] if tail else []
    for item, event in pending:
        if text and item["type"] in search.KINDS:
            item["text"] = search._projection(event)[0][:500]
    return current, [item for item, _ in pending]


def watch(args):
    name, source, sid = resolve(args.session, args.harness)
    store = args.store or default_store()
    previous = version = None
    opened = closing(opencode._connect(source.path)) if name == "opencode" else nullcontext()
    with opened as db:
        while True:
            stamp = (db.execute("PRAGMA data_version").fetchone()[0] if db
                     else search._signature(source.path))
            if stamp != version:
                if db:
                    with db:
                        db.execute("BEGIN")
                        records = opencode._records(db, source.native_id, scoped=True)
                else:
                    records = base.read_jsonl(source.path).records
                previous, items = changes(REGISTRY[name], records, source.native_id, sid,
                                          store, previous, args.tail, args.text)
                del records
                version = stamp
                for item in items:
                    print(json.dumps(item), flush=True)
            if args.once:
                return 0
            time.sleep(args.interval)


def run(args):
    if args.tail < 0 or not math.isfinite(args.interval) or args.interval < 0.1:
        print("follow requires a nonnegative tail and interval >= 0.1 seconds", file=sys.stderr)
        return 2
    try:
        if args.list and not args.session:
            return recent(args.harness, args.tail or 10)
        if not args.session or args.list:
            print("follow requires a session ID or --list", file=sys.stderr)
            return 2
        return watch(args)
    except KeyboardInterrupt:
        return 0
    except search.SearchError as error:
        print(f"follow: {error}", file=sys.stderr)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError,
            ImportError, StopIteration, IndexError):
        print("follow: cannot read session or annotations", file=sys.stderr)
    return 1


def register(sub):
    parser = sub.add_parser("follow", help="stream native session events as JSON lines")
    parser.add_argument("--list", action="store_true", help="list recently modified native sessions")
    parser.add_argument("session", nargs="?", help="full Wadachi or native session ID")
    parser.add_argument("--harness", choices=search.HARNESS)
    parser.add_argument("--store", type=Path, help="annotation store")
    parser.add_argument("--interval", type=float, default=1, help="poll interval in seconds")
    parser.add_argument("--tail", type=int, default=0, help="include N existing events")
    parser.add_argument("--once", action="store_true", help="stop after the first poll")
    parser.add_argument("--text", action="store_true", help="include masked excerpts")
    parser.set_defaults(func=run)
