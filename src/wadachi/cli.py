"""The `wadachi` command.

    wadachi validate PATH...            check session files or stores; exit 1 on any problem
    wadachi digest SESSION [--annotate] print each turn's digest, or digest annotations
    wadachi canonical [FILE]            rewrite JSON lines canonically (RFC 8785)
    wadachi convert HARNESS [PATH...] --store DIR [--hooks LOG]
    wadachi convert HARNESS --list      list discovered native ids, paths and sizes
    wadachi dump [--harness NAME] [--self | --from-herdr | --from-rex] [--store DIR]
    wadachi open [--save | --missing | --reopen [NAME...] | --at TIME] [--json]
    wadachi service (install [--dump MINUTES] | uninstall) [--dry-run]
    wadachi resume SESSION --to TARGET [--cwd DIR] [--turns N] [--store DIR]
    wadachi drop --store DIR [--host NAME] [--link MINUTES]
    wadachi id session HARNESS (--native-id ID | --path PATH)
    wadachi id event SESSION_ID SRC
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from . import __version__
from .canonical import CanonicalError, dumps
from .convert import REGISTRY
from .convert.base import convert, display_path, sessions, write_session
from .digest import annotations, digests
from .ids import event_id, session_id
from .validate import validate_path, validate_session


def _validate(args: argparse.Namespace) -> int:
    problems = []
    for path in args.paths:
        problems += validate_path(path)
    for problem in problems:
        print(problem)
    if not args.quiet:
        print(f"{len(problems)} problem(s)" if problems else "ok", file=sys.stderr)
    return 1 if problems else 0


def _digest(args: argparse.Namespace) -> int:
    session = validate_session(args.session)
    if session.problems and not args.force:
        for problem in session.problems:
            print(problem, file=sys.stderr)
        print("the session is not valid; use --force to digest it anyway", file=sys.stderr)
        return 1
    try:
        if args.annotate:
            for ann in annotations(session.events):
                print(dumps(ann))
        else:
            for _, line in digests(session.events):
                print(line)
    except (ValueError, TypeError, KeyError) as err:
        print(f"cannot digest this session: {err}", file=sys.stderr)
        return 1
    return 0


def _canonical(args: argparse.Namespace) -> int:
    try:
        stream = open(args.file, encoding="utf-8") if args.file else sys.stdin
    except OSError as err:
        print(err, file=sys.stderr)
        return 1
    status = 0
    with stream:
        for n, line in enumerate(stream, start=1):
            if not line.strip():
                continue
            try:
                sys.stdout.write(dumps(json.loads(line)) + "\n")
            except (ValueError, TypeError, CanonicalError) as err:
                print(f"line {n}: {err}", file=sys.stderr)
                status = 1
    return status


def _id(args: argparse.Namespace) -> int:
    try:
        if args.what == "session":
            print(session_id(args.harness, native_id=args.native_id, path=args.path))
        else:
            print(event_id(args.session_id, args.src))
    except ValueError as err:
        print(err, file=sys.stderr)
        return 1
    return 0


def _convert(args: argparse.Namespace) -> int:
    converter = REGISTRY[args.harness]
    try:
        if args.list:
            for session in converter.discover():
                print(f"{session.native_id or ''}\t{display_path(session.path)}\t{session.size}")
        else:
            for session in sessions(converter, args.paths):
                print(write_session(convert(converter, session, args.hooks), args.store))
    except (OSError, ValueError, TypeError, sqlite3.Error) as err:
        print(f"cannot convert {args.harness}: {err}", file=sys.stderr)
        return 1
    return 0


def _dump(args: argparse.Namespace) -> int:
    from .dump import DumpError, dump

    try:
        return dump(args.store, args.harness, args.self, args.from_herdr, args.keep_raw, args.allow_inside_git,
                    from_rex=args.from_rex)
    except DumpError as err:
        print(str(err), file=sys.stderr)
        return 2


def _open(args: argparse.Namespace) -> int:
    import time

    from . import live

    def show(agents):
        for a in agents:
            print(f"{a['name']}  {a['harness']}  {a.get('state') or ''}".rstrip())
            print(f"  {a['session'] or 'session id not known'}\n  {display_path(Path(a['cwd'])) if a['cwd'] else 'folder not known'}")
        if not agents:
            print("none")

    try:
        if args.at is not None:
            at = live.parse_time(args.at)
            row = next((r for r in reversed(live.history()) if r["t"] <= at), None)
            if row is None:
                print("nothing was noted by then", file=sys.stderr)
                return 1
            if args.json:
                print(json.dumps(row, ensure_ascii=False))
                return 0
            print("noted " + time.strftime("%Y-%m-%d %H:%M", time.localtime(row["t"])))
            if row.get("down"):
                print("Rex did not answer")
            else:
                show(row["open"])
            return 0
        now = live.snapshot()
        if args.save:
            live.save(now)
            return 0
        if args.missing or args.reopen is not None:
            gone = live.missing(now["open"], live.history())
            if args.missing:
                print(json.dumps(gone, ensure_ascii=False)) if args.json else show(gone)
                return 0
            failed = 0
            for name in set(args.reopen) - {a["name"] for a in gone}:
                print(f"{name}: not missing", file=sys.stderr)
                failed = 1
            for agent in gone:
                if args.reopen and agent["name"] not in args.reopen:
                    continue
                opened = live.reopen(agent)
                failed |= not opened
                print(f"{agent['name']}: {'opened' if opened else 'cannot be opened: its session id or folder is not known, or Rex refused'}")
            return int(failed)
        print(json.dumps(now, ensure_ascii=False)) if args.json else show(now["open"])
        return 0
    except live.RexMissing as err:
        print(err, file=sys.stderr)
        return 2
    except live.RexDown as err:
        if args.save:
            live.save_down()   # noted, so the run itself did its work
            return 0
        print(err, file=sys.stderr)
        return 1
    except live.RexError as err:   # an incomplete look is never noted
        print(err, file=sys.stderr)
        return 1
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        print(err, file=sys.stderr)
        return 1


def _service(args: argparse.Namespace) -> int:
    from . import live, service

    try:
        if args.what == "uninstall":
            for path in [p for p in service.files(1) if p.exists()] if args.dry_run else service.uninstall():
                print(path)
            return 0
        live.rex_command()
        if args.dry_run:
            for path, data in service.files(args.dump).items():
                print(f"# {path}\n{data.decode()}")
            return 0
        for path in service.install(args.dump):
            print(path)
    except (OSError, ValueError) as err:
        print(err, file=sys.stderr)
        return 1
    return 0


def _resume(args: argparse.Namespace) -> int:
    import shlex

    from .resume import resume

    try:
        view, result = resume(args.session, args.to, args.store, args.cwd, args.turns, args.tool_chars, args.model, args.into)
    except (OSError, ValueError, TypeError, ImportError, sqlite3.Error, subprocess.SubprocessError) as err:
        print(f"cannot resume: {err}", file=sys.stderr)
        return 1
    left = ", ".join(f"{k} {n}" for k, n in sorted(view.left_out.items()))
    print(f"{view.header['id']}: {len(view.items) - 1} items, {view.chars} characters"
          + (f"; left out: {left}" if left else ""), file=sys.stderr)
    if isinstance(result, str):
        sys.stdout.write(result)
    else:
        print(f"cd {shlex.quote(str(args.cwd.resolve()))} && {shlex.join(result)}")
    return 0


def _drop(args: argparse.Namespace) -> int:
    from .drop import Doors, serve

    try:
        if args.link is not None:
            where = f"https://{args.host}" if args.host else f"http://{args.listen}"
            print(f"{where}/#{Doors(args.state).link(args.link)}")
        else:
            serve(args.store, args.state, args.listen, args.host, args.command_line)
    except (OSError, ValueError) as err:
        print(f"cannot drop: {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wadachi", description="Tools for wadachi session records.")
    parser.add_argument("--version", action="version", version=f"wadachi {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("validate", help="check session files or stores")
    p.add_argument("paths", nargs="+")
    p.add_argument("-q", "--quiet", action="store_true", help="print problems only")
    p.set_defaults(func=_validate)

    p = sub.add_parser("digest", help="one counted line per turn")
    p.add_argument("session")
    p.add_argument("--annotate", action="store_true", help="print digest annotations as JSON lines")
    p.add_argument("--force", action="store_true", help="digest even if the session is not valid")
    p.set_defaults(func=_digest)

    p = sub.add_parser("canonical", help="rewrite JSON lines canonically")
    p.add_argument("file", nargs="?")
    p.set_defaults(func=_canonical)

    p = sub.add_parser("convert", help="convert harness records to wadachi")
    p.add_argument("harness")
    p.add_argument("paths", type=Path, nargs="*")
    p.add_argument("--store", type=Path)
    p.add_argument("--hooks", type=Path)
    p.add_argument("--list", action="store_true", help="list discovered native ids, paths and sizes")
    p.set_defaults(func=_convert)

    from .dump import default_store

    p = sub.add_parser("dump", help="dump discovered sessions without printing content")
    p.add_argument("--store", type=Path, default=default_store())
    p.add_argument("--harness")
    select = p.add_mutually_exclusive_group()
    select.add_argument("--self", action="store_true", help="only the calling agent's session")
    select.add_argument("--from-herdr", action="store_true", help="only session ids in Herdr's live snapshot")
    select.add_argument("--from-rex", action="store_true", help="only sessions of the agents open in Rex now")
    p.add_argument("--keep-raw", action="store_true", help="retain source snapshots under raw/<sha256>")
    p.add_argument("--allow-inside-git", action="store_true", help="allow the store inside a git working tree")
    p.set_defaults(func=_dump)

    p = sub.add_parser("open", help="the agents open in Rex now, with their session ids")
    what = p.add_mutually_exclusive_group()
    what.add_argument("--save", action="store_true", help="note them in the log, if anything changed")
    what.add_argument("--missing", action="store_true", help="those that went away with Rex or the machine")
    what.add_argument("--reopen", nargs="*", metavar="NAME", help="open the missing ones again, or only those named")
    what.add_argument("--at", metavar="TIME", help="those that were open at 'YYYY-MM-DD HH:MM', local time")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_open)

    p = sub.add_parser("service", help="note open agents in the background, on Linux and macOS")
    p.add_argument("what", choices=("install", "uninstall"))
    p.add_argument("--dump", type=int, metavar="MINUTES", help="also dump every session this often")
    p.add_argument("--dry-run", action="store_true", help="show the files and change nothing")
    p.set_defaults(func=_service)

    from .resume import TARGETS, TOOL_CHARS

    p = sub.add_parser("resume", help="continue a recorded session in another CLI or chat")
    p.add_argument("session", help="session id in the store, session file, or exported web chat")
    p.add_argument("--to", required=True, choices=TARGETS)
    p.add_argument("--store", type=Path, default=default_store())
    p.add_argument("--cwd", type=Path, default=Path("."), help="where the new session works (default: here)")
    p.add_argument("--turns", type=int, help="only the last N turns; earlier ones become digest lines")
    p.add_argument("--model", help="the model to continue with, as the target CLI names it")
    p.add_argument("--into", help="pi-roam only: the session to continue in, by id or its store.sqlite")
    p.add_argument("--tool-chars", type=int, default=TOOL_CHARS, help="longest tool input or output kept whole")
    p.set_defaults(func=_resume)

    p = sub.add_parser("drop", help="serve a page to drop exported web chats on")
    p.add_argument("--store", type=Path, default=default_store())
    p.add_argument("--listen", default="127.0.0.1:8460")
    p.add_argument("--host", help="the public name, when a tunnel or HTTPS proxy is before it")
    p.add_argument("--state", type=Path, default=Path.home() / ".config/wadachi/drop.json", help="sign-ins, as hashes")
    p.add_argument("--command-line", metavar="TEXT", help="the command the page shows, with {id} and {target}")
    p.add_argument("--link", type=float, metavar="MINUTES", help="print a sign-in link that works once, and exit")
    p.set_defaults(func=_drop)

    p = sub.add_parser("id", help="derive a session or event id")
    ids = p.add_subparsers(dest="what", required=True)
    q = ids.add_parser("session")
    q.add_argument("harness")
    group = q.add_mutually_exclusive_group(required=True)
    group.add_argument("--native-id")
    group.add_argument("--path")
    q = ids.add_parser("event")
    q.add_argument("session_id")
    q.add_argument("src", help="the event's src, such as f1:@abc#/content/2")
    p.set_defaults(func=_id)

    args = parser.parse_args(argv)
    if args.command == "dump" and args.harness is not None and args.harness not in REGISTRY:
        parser.error(f"unknown harness: {args.harness}")
    if args.command == "service" and args.dump is not None and args.dump < 1:
        parser.error("--dump takes a number of minutes, 1 or more")
    if args.command == "convert":
        if args.harness not in REGISTRY:
            parser.error(f"unknown harness: {args.harness}")
        if args.list and (args.paths or args.store is not None or args.hooks is not None):
            parser.error("--list cannot be combined with paths, --store or --hooks")
        if not args.list and args.store is None:
            parser.error("convert requires --store DIR")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
