"""The `wadachi` command.

    wadachi validate PATH...            check session files or stores; exit 1 on any problem
    wadachi digest SESSION [--annotate] print each turn's digest, or digest annotations
    wadachi canonical [FILE]            rewrite JSON lines canonically (RFC 8785)
    wadachi convert HARNESS [PATH...] --store DIR [--hooks LOG]
    wadachi convert HARNESS --list      list discovered native ids, paths and sizes
    wadachi dump [--harness NAME] [--self | --from-herdr] [--store DIR]
    wadachi find [WORD...] [--exact] [--store DIR]
    wadachi show SESSION [TURN] [--store DIR]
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


def _validate(args: argparse.Namespace) -> int:
    from .validate import validate_path

    problems = []
    for path in args.paths:
        problems += validate_path(path)
    for problem in problems:
        print(problem)
    if not args.quiet:
        print(f"{len(problems)} problem(s)" if problems else "ok", file=sys.stderr)
    return 1 if problems else 0


def _digest(args: argparse.Namespace) -> int:
    from .validate import validate_session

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
        return dump(args.store, args.harness, args.self, args.from_herdr, args.keep_raw, args.allow_inside_git)
    except DumpError as err:
        print(str(err), file=sys.stderr)
        return 2


def _search(args: argparse.Namespace) -> int:
    from .search import HARNESS, SearchError, family, find, query, show

    agent = any(REGISTRY[name].caller_present() for name in HARNESS)
    terminal = sys.stdout.isatty() and not args.json and not agent
    text = terminal or args.text

    def read(db):
        if args.command == "tree":
            return family(db, args.session)
        if args.command in ("fork", "frankenstein"):
            from .assemble import assemble

            if args.command == "fork":
                return assemble(db, [f"{args.session}:1-{args.at}"], text=args.text, fork=True)
            return assemble(db, args.selectors, text=args.text)
        if args.limit < 1:
            raise SearchError("limit must be positive")
        if args.command == "show":
            return show(db, args.session, args.turn, text, args.limit)
        if args.per_session < 1:
            raise SearchError("per-session must be positive")
        exclude = [] if args.include_current else [
            session_id(name, native) for name in HARNESS if (native := REGISTRY[name].self_id())
        ]
        return find(db, args.words, exact=args.exact, harness=args.harness, project=args.project,
                    path=args.path, since=args.since, until=args.until, limit=args.limit,
                    text=text, per_session=args.per_session, exclude=exclude, family_of=args.family)

    try:
        sessions = query(args.store, read)
    except SearchError as err:
        print(f"cannot {args.command}: {err}", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        # A parser or SQLite error can contain source text.
        print(f"cannot {args.command}: check the store, privacy layers and search index", file=sys.stderr)
        return 1
    if not terminal or args.command in ("fork", "frankenstein", "tree"):
        print(json.dumps(sessions, ensure_ascii=False))
        return 0

    def short(value):
        line = " ".join("".join(c if c.isprintable() else " " for c in value).split())
        return line[:200] + ("…" if len(line) > 200 else "")

    for session in sessions:
        print(session["session"], session["harness"], session.get("updated", ""), short(session.get("excerpt") or ""))
        if "matched_turns" in session:
            print(f"  {session['matched_turns']} turns, {session['matched_events']} events")
        for turn in session.get("turns", []):
            for hit in turn["events"]:
                value = hit["text"]
                if args.command == "show" and args.turn is not None:
                    value = "".join(c if c.isprintable() or c in "\n\t" else " " for c in value)
                else:
                    value = short(value)
                print(f"  t{turn['turn']} {hit['event']} {hit['type']}  {value}")
    if not sessions:
        print("No matches.")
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
    p.add_argument("--keep-raw", action="store_true", help="retain source snapshots under raw/<sha256>")
    p.add_argument("--allow-inside-git", action="store_true", help="allow the store inside a git working tree")
    p.set_defaults(func=_dump)

    from .search import HARNESS, boundary

    for command, help_text in (("find", "search events or list recent sessions"), ("show", "read a session or turn")):
        p = sub.add_parser(command, help=help_text)
        p.add_argument("--store", type=Path, default=default_store())
        p.add_argument("--json", action="store_true", help="JSON references, also on a terminal")
        p.add_argument("--text", action="store_true", help="include masked excerpts in JSON")
        if command == "find":
            p.add_argument("words", nargs="*", help="word prefixes in one event, then across a turn")
            p.add_argument("--family", metavar="SID", help="limit to one linked family")
            p.add_argument("--per-session", type=int, default=3, help="maximum turns per session (default 3)")
            p.add_argument("--include-current", action="store_true", help="include the calling session")
            p.add_argument("--exact", action="store_true", help="match whole words")
            p.add_argument("--harness", choices=HARNESS)
            p.add_argument("--project", "--cwd", help="substring of the session working directory")
            p.add_argument("--path", help="substring of a path on the matching event")
            p.add_argument("--since", type=boundary, help="inclusive date (UTC), timestamp or age like 7d")
            p.add_argument("--until", type=boundary, help="exclusive date (UTC), timestamp or age like 1h")
            p.add_argument("--limit", type=int, default=10, help="maximum sessions (default 10)")
        else:
            p.add_argument("--limit", type=int, default=20, help="maximum turns in the overview (default 20)")
            p.add_argument("session", help="session id or unique prefix")
            p.add_argument("turn", type=int, nargs="?")
        p.set_defaults(func=_search)

    for command, help_text in (("tree", "list linked sessions as JSON"),
                               ("fork", "preview a conversation through a turn as constructed JSON"),
                               ("frankenstein", "assemble a labelled view of selected turns as JSON")):
        p = sub.add_parser(command, help=help_text)
        p.add_argument("--store", type=Path, default=default_store())
        p.add_argument("--json", action="store_true", help="JSON (default)")
        p.add_argument("--text", action="store_true", help="include masked dialogue in constructed views")
        if command == "frankenstein":
            p.add_argument("selectors", nargs="+", metavar="SID:N[-M]")
        else:
            p.add_argument("session")
            if command == "fork":
                p.add_argument("--at", type=int, required=True, help="last included turn")
        p.set_defaults(func=_search)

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

    from . import activity, follow
    activity.register(sub)
    follow.register(sub)
    args = parser.parse_args(argv)
    if args.command == "dump" and args.harness is not None and args.harness not in REGISTRY:
        parser.error(f"unknown harness: {args.harness}")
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
