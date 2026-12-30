"""Report counts for a common UTC window across independent stores."""

import io
import json
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from . import search
from .dump import default_store, dump
from .times import from_unix

FIELDS = ("sessions", "prompts", "steers", "calls", "replies")


def local(store, start, end, refresh):
    def read(db):
        rows = db.execute("""
            SELECT s.harness,count(distinct e.sid),sum(e.kind='prompt'),sum(e.kind='steer'),
                   sum(e.kind='tool_call'),sum(e.kind='assistant_text')
            FROM events e JOIN sessions s USING(sid) WHERE e.at>=? AND e.at<?
            GROUP BY s.harness""", (start, end))
        return {name: dict(zip(FIELDS, counts)) for name, *counts in rows}

    failed = []
    with redirect_stderr(io.StringIO()) as notices, redirect_stdout(io.StringIO()):
        if refresh:
            failed = [name for name in search.HARNESS if dump(store, name)]
        counts = search.query(store, read)
    return dict(harnesses=counts, warnings=bool(failed or notices.getvalue()))


def remote(host, since, until, refresh):
    def rex(*args):
        return subprocess.run(["rex", "--autostart=false", "-S", host, "--timeout", "300s", *args],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              check=True, text=True, timeout=310).stdout.strip()

    command = ["wadachi", "activity", "--json", "--since", since, "--until", until]
    if refresh:
        command.append("--refresh")
    session = rex("new", "--keep-open", "--", *command)
    if not re.fullmatch(r"session:[0-9a-f-]+", session):
        raise ValueError("unexpected Rex session")
    block = rex("block", "ls", "-s", session, "-q", "--short=false")
    if not re.fullmatch(r"block:[0-9a-f-]+", block):
        raise ValueError("unexpected Rex block")
    try:
        rex("wait", "-s", session, "--for", "5m", block)
        result = json.loads(rex("capture", "-s", session, "-b", block, "--trim", "--unwrap"))
    finally:
        rex("block", "close", "-s", session, block)
    if result["since"] != since or result["until"] != until:
        raise ValueError("peer time window mismatch")
    report = result["hosts"]["local"]
    counts = report["harnesses"]
    if not isinstance(counts, dict) or type(report["warnings"]) is not bool:
        raise ValueError("invalid peer report")
    for name, row in counts.items():
        if (name not in search.HARNESS or not isinstance(row, dict) or set(row) != set(FIELDS)
                or any(type(n) is not int or n < 0 for n in row.values())):
            raise ValueError("invalid peer counts")
    return dict(harnesses=counts, warnings=report["warnings"])


def run(args):
    try:
        end = search.boundary(args.until) if args.until else time.time_ns()
        start = search.boundary(args.since)
        if start >= end or any(not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", h)
                               or h == "local" for h in args.peer):
            raise ValueError
        since, until = (from_unix(*divmod(t, 10**9)) for t in (start, end))
    except (ValueError, OverflowError):
        print("activity: invalid time window or peer", file=sys.stderr)
        return 2
    hosts = {}
    for host in dict.fromkeys(["local", *args.peer]):
        try:
            hosts[host] = (local(args.store or default_store(), start, end, args.refresh)
                           if host == "local" else remote(host, since, until, args.refresh))
        except (OSError, sqlite3.Error, subprocess.SubprocessError, ValueError, TypeError,
                KeyError, ImportError, OverflowError):
            hosts[host] = {"unavailable": True}
    if args.json:
        print(json.dumps(dict(since=since, until=until, hosts=hosts), separators=(",", ":")))
    else:
        print(f"{since} to {until} (exclusive)")
        for host, result in hosts.items():
            status = "unavailable" if result.get("unavailable") else (
                "partial" if result["warnings"] else "ok")
            print(f"{host} [{status}]")
            for name, row in result.get("harnesses", {}).items():
                print(" ", name, *(f"{key}={row[key]}" for key in FIELDS))
    return int(any(report.get("warnings", True) for report in hosts.values()))


def register(sub):
    parser = sub.add_parser("activity", help="count indexed activity locally and on Rex peers")
    parser.add_argument("--since", default="24h")
    parser.add_argument("--until")
    parser.add_argument("--store", type=Path, help="local store")
    parser.add_argument("--refresh", action="store_true", help="run native dumps on each host first")
    parser.add_argument("--peer", action="append", default=[], help="Rex host (repeatable)")
    parser.add_argument("--json", action="store_true")
    parser.set_defaults(func=run)
