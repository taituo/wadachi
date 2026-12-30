"""Private, disposable search index over converted sessions."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sqlite3
import stat
import sys
import time
from datetime import datetime, timezone
from contextlib import closing
from pathlib import Path

from .times import from_source, instant_ns

VERSION = 6  # Bump when the projection, masking rules or schema change.
RESULT_LIMIT = 2000
HARNESS = ("claude-code", "codex", "opencode")
KINDS = ("prompt", "steer", "assistant_text", "tool_call", "tool_result")
SCHEMA = """
CREATE TABLE sessions(sid TEXT PRIMARY KEY, signature TEXT, policy TEXT, harness TEXT,
                      cwd TEXT, updated INTEGER);
CREATE TABLE unsafe_cuts(sid TEXT, turn INTEGER, PRIMARY KEY(sid, turn));
CREATE TABLE links(child TEXT PRIMARY KEY, parent TEXT, relation TEXT, inferred INTEGER, event TEXT);
CREATE TABLE events(id INTEGER PRIMARY KEY, sid TEXT, eid TEXT, turn INTEGER,
                    kind TEXT, at INTEGER, paths TEXT, capped INTEGER);
CREATE INDEX by_session ON events(sid, turn);
CREATE VIRTUAL TABLE words USING fts5(body, tokenize='unicode61 remove_diacritics 0');
"""


class SearchError(ValueError):
    pass


# Apply before clipping or tokenization. An explicit secrets annotation takes
# precedence over pattern matching and suppresses the entire marked event.
_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S)
_CREDENTIAL = re.compile(
    r"""(?ix)
    \b(?:bearer|basic)\s+[\w.+/=-]{12,}
    | \b[a-z]{1,16}://[^/\s:@]+:[^/\s@]+@
    | \b(?:mysql|mariadb|mysqldump)\b[^\n;|]{0,256}?\s-p\s*[^\s;|]+
    | (?:--(?:password|passwd|token|secret|api[_-]?key)\s+
       | \b(?:[\w.-]{0,48}[_-])?(?:pass(?:word|wd)?|pgpassword|pwd|token|secret|clientsecret|
          (?:api|secret|access)[_-]?key|authorization)["']?[ \t]*[:=]\s*)
      (?:(?:bearer|basic|token)\s+)?(?:"(?:\\.|[^"\\])*"|'[^']*'|[^\s,;]+)
    | \b(?:sk-[\w-]{8,}|gh[pousr]_[\w-]{8,}|github_pat_[\w-]+|AKIA[A-Z0-9]{16}|xox[baprs]-[\w-]+
           |(?:sk_live_|sk_test_|glpat-|AIza|hf_|npm_)[\w-]{8,})
    | \beyJ[\w-]+\.[\w-]+\.[\w-]+
    """
)


def mask(text: str) -> str:
    return _CREDENTIAL.sub("[masked]", _KEY.sub("[masked]", text))


def _projection(event: dict) -> tuple[str, str, bool]:
    data = event["data"]
    paths = list(data.get("paths", []))
    text = data.get("text", "")
    if event["type"] == "tool_call":
        args = data.get("args", {})
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                pass
        command = args if isinstance(args, str) else ""
        if isinstance(args, dict):
            command = args.get("command") or args.get("cmd") or args.get("script") or ""
            for key in ("path", "file_path", "filePath", "workdir", "cwd"):
                if isinstance(args.get(key), str) and args[key] not in paths:
                    paths.append(args[key])
        if isinstance(command, list):
            command = " ".join(map(str, command))
        text = f"{data.get('tool', '')} {command}"
    # Bound work on multi-megabyte results. Include a lookahead so a token
    # crossing the display boundary is still detected.
    capped = event["type"] == "tool_result" and len(text) > RESULT_LIMIT
    if capped:
        text = mask(text[:RESULT_LIMIT + 256])[:RESULT_LIMIT]
    else:
        text = mask(text)
    names = mask("\n".join(paths))
    return text + ("\n" + names if names else ""), names, capped


def _lines(path: Path):
    with path.open("rb") as stream:
        if path.suffix == ".zst":
            try:
                import zstandard
            except ImportError:
                raise ImportError("install wadachi[zstd] to search compressed records") from None
            try:
                with io.BufferedReader(zstandard.ZstdDecompressor().stream_reader(stream)) as reader:
                    for line in reader:
                        yield json.loads(line)
            except zstandard.ZstdError:
                raise SearchError("cannot decompress record") from None
        else:
            for line in stream:
                yield json.loads(line)


def _signature(path: Path) -> str:
    st = path.stat()
    return f"{path.suffix}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}"


def _files(folder: Path) -> tuple[dict[str, Path | None], int]:
    files = {}
    skipped = 0
    for path in folder.iterdir():
        if path.name.endswith((".jsonl", ".jsonl.zst")):
            match = re.fullmatch(r"(s_[0-9a-f]{16})\.jsonl(?:\.zst)?", path.name)
            if not match:
                skipped += 1
                continue
            sid = match[1]
            files[sid] = None if sid in files else path
    return files, skipped


def hidden_events(layers):
    hidden = set()
    for layer in layers:
        for row in _lines(layer):
            if not re.fullmatch(r"[es]_[0-9a-f]{16}", row["on"]):
                raise SearchError("bad annotation target")
            if layer.parent.name == "noise" and type(row["v"]) is not bool:
                raise SearchError("bad noise value")
            if layer.parent.name == "secrets" or row["v"] is True:
                hidden.add(row["on"])
    return hidden


def _add(db, sid, path, signature, layers, policy):
    hidden = hidden_events(layers)
    with closing(_lines(path)) as rows:
        header = next(rows, {})
        if header.get("id") != sid:
            raise SearchError("session id does not match filename")
        harness = header["harness"]["name"]
        if sid in hidden or harness not in HARNESS:
            db.execute("INSERT INTO sessions VALUES(?,?,?,NULL,NULL,NULL)", (sid, signature, policy))
            return
        parent = header.get("parent", {})
        if (parent.get("relation") in ("fork", "resume", "continuation", "subagent")
                and re.fullmatch(r"s_[0-9a-f]{16}", parent.get("session", ""))):
            inferred = any(k.startswith("parent") for k in header.get("how", {}))
            event = parent.get("event")
            if event and not re.fullmatch(r"e_[0-9a-f]{16}", event):
                raise SearchError("invalid branch point")
            db.execute("INSERT INTO links VALUES(?,?,?,?,?)",
                       (sid, parent["session"], parent["relation"], inferred, event))
        started = instant_ns(header["started_at"]) if "started_at" in header else None
        updated = started
        if "ended_at" in header:
            updated = instant_ns(header["ended_at"])
        # A filtered timeline can end on narration when a later answer is
        # hidden. Preserve only the cut decision, never the excluded content.
        blocked = set()
        unfinished = set()
        for event in rows:
            turn, kind = event["turn"], event["type"]
            if kind == "interrupt" or (kind in KINDS and event["id"] in hidden):
                blocked.add(turn)
            if kind in ("error", "subagent_start", "tool_call"):
                unfinished.add(turn)
            elif kind == "assistant_text":
                unfinished.discard(turn)
            if kind in ("prompt", "steer", "assistant_text"):
                data = event["data"]
                if data.get("text_truncated") or not data.get("text", "").strip():
                    blocked.add(turn)
            at = instant_ns(event["t"]) if "t" in event else None
            if at is not None and (updated is None or updated < at):
                updated = at
            if event["type"] not in KINDS or event["id"] in hidden:
                continue
            if not re.fullmatch(r"e_[0-9a-f]{16}", event["id"]) or type(event["turn"]) is not int:
                raise SearchError("invalid event reference")
            body, paths, capped = _projection(event)
            values = (sid, event["id"], event["turn"], event["type"], at if at is not None else started, paths, capped)
            row = db.execute("INSERT INTO events VALUES(NULL,?,?,?,?,?,?,?)", values)
            db.execute("INSERT INTO words(rowid,body) VALUES(?,?)", (row.lastrowid, body))
        db.executemany("INSERT INTO unsafe_cuts VALUES(?,?)", ((sid, n) for n in blocked | unfinished))
        db.execute("INSERT INTO sessions VALUES(?,?,?,?,?,?)",
                   (sid, signature, policy, harness, mask(header.get("cwd", "")), updated))


class _Rebuild(Exception):
    pass


def _refresh(db, store, *, check_only=False):
    files, skipped = _files(store / "sessions")
    layers = {}
    for name in ("secrets", "noise"):
        try:
            annotations, stray = _files(store / "annotations" / name)
        except FileNotFoundError:
            continue
        skipped += stray
        for sid, path in annotations.items():
            layers.setdefault(sid, []).append(path)
    old = {sid: (sig, policy) for sid, sig, policy in db.execute("SELECT sid,signature,policy FROM sessions")}
    for sid in sorted(old.keys() | files.keys()):
        path = files.get(sid)
        masks = layers.get(sid, [])
        try:
            if sid in files and (path is None or None in masks):
                raise ValueError("ambiguous session or annotation")
            signature = _signature(path) if path else None
            policy = str([(p.parent.name, _signature(p)) for p in masks])
        except (OSError, ValueError):
            skipped += 1
            if sid in old:
                if check_only:
                    return None
                raise _Rebuild
            continue
        if old.get(sid) == (signature, policy):
            continue
        if path and old.get(sid) == ("failed:" + signature, policy):
            skipped += 1
            continue
        if check_only:
            return None
        if sid in old:
            if old[sid][1] != policy or (not path and sqlite3.sqlite_version_info < (3, 42)):
                raise _Rebuild
            # FTS secure deletion rewrites posting lists for every word.
            # Pay that cost on removal, not on every live session update.
            if not path:
                db.execute("INSERT INTO words(words,rank) VALUES('secure-delete',1)")
            db.execute("DELETE FROM words WHERE rowid IN (SELECT id FROM events WHERE sid=?)", (sid,))
            if not path:
                db.execute("INSERT INTO words(words,rank) VALUES('secure-delete',0)")
            db.execute("DELETE FROM events WHERE sid=?", (sid,))
            db.execute("DELETE FROM links WHERE child=?", (sid,))
            db.execute("DELETE FROM unsafe_cuts WHERE sid=?", (sid,))
            db.execute("DELETE FROM sessions WHERE sid=?", (sid,))
        if path:
            # Remove the old version even if only part of the new one parses.
            db.execute("SAVEPOINT record")
            try:
                _add(db, sid, path, signature, masks, policy)
            except (OSError, ImportError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as err:
                db.execute("ROLLBACK TO record")
                # Negative cache for deterministic parse failures only. The
                # signature starts with a dot, so the prefix cannot collide.
                if not isinstance(err, (OSError, ImportError)):
                    db.execute("INSERT INTO sessions VALUES(?,?,?,NULL,NULL,NULL)",
                               (sid, "failed:" + signature, policy))
                if isinstance(err, ImportError):
                    print("install wadachi[zstd] to search compressed records", file=sys.stderr)
                skipped += 1
            db.execute("RELEASE record")
    return skipped


def index_path(store: Path) -> Path:
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    key = hashlib.sha256(os.fsencode(store.resolve())).hexdigest()
    return data / "wadachi" / "search" / (key + ".sqlite3")


def query(store: Path, operation):
    """Refresh and read in the same transaction. Retry only a broken cache."""
    if not (store / "sessions").is_dir():
        raise SearchError("no sessions directory in store")
    path = index_path(store)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    for attempt in range(2):
        try:
            try:
                path.touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise SearchError("refusing linked index")
                if stat.S_IMODE(info.st_mode) != 0o600:
                    path.chmod(0o600)
            with closing(sqlite3.connect(path, timeout=60)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA temp_store=MEMORY")
                db.execute("PRAGMA secure_delete=ON")
                # Unchanged readers can share a read lock. Recheck after
                # taking the writer lock since another builder may have won.
                db.execute("BEGIN")
                skipped = None
                if db.execute("PRAGMA user_version").fetchone()[0] == VERSION:
                    skipped = _refresh(db, store, check_only=True)
                if skipped is None:
                    db.rollback()
                    db.execute("BEGIN IMMEDIATE")
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                    if not version and not db.execute("SELECT 1 FROM sqlite_master").fetchone():
                        for statement in SCHEMA.strip().rstrip(";").split(";"):
                            db.execute(statement)
                        db.execute(f"PRAGMA user_version={VERSION}")
                    elif version != VERSION:
                        raise _Rebuild
                    skipped = _refresh(db, store)
                if skipped:
                    print(f"skipped: {skipped}", file=sys.stderr)
                return operation(db)
        except sqlite3.DatabaseError as exc:
            if "locked" in str(exc):
                raise SearchError("search index is busy, retry shortly") from None
            if not any(msg in str(exc) for msg in ("malformed", "not a database", "no such table", "no such column")):
                raise
        except _Rebuild:
            pass
        if attempt:
            raise SearchError("cannot rebuild search index")
        path.unlink(missing_ok=True)


def boundary(value: str) -> int:
    relative = re.fullmatch(r"(\d+)([hdw])", value)
    if relative:
        hours = {"h": 1, "d": 24, "w": 168}[relative[2]]
        return time.time_ns() - int(relative[1]) * hours * 3600_000_000_000
    if len(value) == 10:
        value += "T00:00:00Z"
    return instant_ns(from_source(value) or value)


def _group(rows, limit: int, text: bool, per_session: int | None = None) -> list[dict]:
    sessions = {}
    seen = set()
    for row in rows:
        sid = row["sid"]
        if sid not in sessions:
            if len(sessions) >= limit:
                continue
            sessions[sid] = {"session": sid, "harness": row["harness"], "turns": {}}
        session = sessions[sid]
        turns = session["turns"]
        n = row["turn"]
        if per_session is not None:
            session["matched_events"] = session.get("matched_events", 0) + 1
            if (sid, n) not in seen:
                session["matched_turns"] = session.get("matched_turns", 0) + 1
                seen.add((sid, n))
            if n not in turns and len(turns) >= per_session:
                continue
        turn = turns.setdefault(n, {"turn": n, "events": []})
        if per_session is not None and len(turn["events"]) >= 2:
            continue
        event = {"event": row["eid"], "type": row["kind"]}
        if row["capped"]:
            event["capped"] = True
        if text:
            event["text"] = row["excerpt"]
        turn["events"].append(event)
    for session in sessions.values():
        session["turns"] = list(session["turns"].values())
    return list(sessions.values())


def find(db, words, *, exact=False, harness=None, project=None, path=None, since=None, until=None,
         limit=10, text=False, per_session=3, exclude=(), family_of=None) -> list[dict]:
    filters = ["s.harness IS NOT NULL"]
    values = []
    for value, clause in ((harness, "s.harness=?"), (project, "instr(s.cwd,?)>0"),
                          (path, "instr(e.paths,?)>0"), (since, "e.at>=?"), (until, "e.at<?")):
        if value is not None:
            filters.append(clause)
            values.append(value)
    if family_of:
        members = family(db, family_of)
        filters.append("s.sid IN (" + ",".join("?" for _ in members) + ")")
        values.extend(m["session"] for m in members)
    for sid in exclude:
        filters.append("s.sid<>?")
        values.append(sid)
    where = " AND ".join(filters)
    if not words:
        # Pick the first qualifying event per session, then fetch at most
        # limit excerpts. Listing references need not open the text table.
        join = "LEFT JOIN events e ON e.sid=s.sid" if any(v is not None for v in (path, since, until)) else ""
        first = "min(e.id)" if join else "(SELECT min(id) FROM events WHERE sid=s.sid)"
        rows = db.execute(f"""
            SELECT s.sid,s.harness,s.updated,{first} AS first_id FROM sessions s {join}
            WHERE {where} GROUP BY s.sid ORDER BY s.updated DESC, s.sid LIMIT ?""", (*values, limit))
        result = []
        for row in rows:
            item = {"session": row["sid"], "harness": row["harness"]}
            if row["updated"] is not None:
                stamp = datetime.fromtimestamp(row["updated"] // 10**9, timezone.utc)
                item["updated"] = stamp.strftime("%Y-%m-%dT%H:%M:%SZ")
            if text and row["first_id"] is not None:
                item["excerpt"] = db.execute("SELECT substr(body,1,160) FROM words WHERE rowid=?",
                                             (row["first_id"],)).fetchone()[0]
            result.append(item)
        return result
    terms = re.findall(r"[^\W_]+", " ".join(words))
    if not terms:
        raise SearchError("query needs a word")
    pieces = [f'"{term}"' + ("" if exact else "*") for term in dict.fromkeys(terms)]
    detail = "substr(snippet(words,0,'«','»','…',20),1,400)" if text else "NULL"
    sql = f"""
        SELECT s.sid,s.harness,e.turn,e.eid,e.kind,e.capped,{detail} AS excerpt
        FROM words JOIN events e ON e.id=words.rowid JOIN sessions s ON s.sid=e.sid
        WHERE words MATCH ? AND {where}
        ORDER BY bm25(words),s.sid,e.id"""
    rows = db.execute(sql, (" AND ".join(pieces), *values))
    result = _group(rows, limit, text, per_session)
    if result or len(pieces) == 1:
        return result

    # If the words span a question and its reply, intersect their turn
    # references. Apply all filters to each contributing event.
    common = None
    for term in pieces:
        hits = db.execute(f"""SELECT e.sid,e.turn FROM words JOIN events e ON e.id=words.rowid
                              JOIN sessions s ON s.sid=e.sid WHERE words MATCH ? AND {where}""",
                          (term, *values))
        turns = {(row["sid"], row["turn"]) for row in hits}
        common = turns if common is None else common & turns
        if not common:
            return []
    rows = db.execute(sql, (" OR ".join(pieces), *values))
    result = _group((r for r in rows if (r["sid"], r["turn"]) in common), limit, text, per_session)
    for session in result:
        session["match"] = "turn"
    return result


def resolve(db, sid: str) -> str:
    matches = db.execute("SELECT sid FROM sessions WHERE harness IS NOT NULL AND instr(sid,?)=1", (sid,)).fetchall()
    if not sid or len(matches) != 1:
        raise SearchError("unknown or ambiguous session id")
    return matches[0][0]


def family(db, sid: str) -> list[dict]:
    """Visible connected component. Keep inferred links distinct and tolerate cycles."""
    root = resolve(db, sid)
    nodes = {r["sid"]: r["harness"] for r in db.execute("SELECT sid,harness FROM sessions WHERE harness IS NOT NULL")}
    links = {}
    neighbors = {key: set() for key in nodes}
    for child, parent, relation, inferred, event in db.execute("SELECT * FROM links"):
        if parent in nodes and child in nodes:
            neighbors[parent].add(child)
            neighbors[child].add(parent)
            links[child] = {"session": parent, "relation": relation, "inferred": bool(inferred)}
            if event and db.execute("SELECT 1 FROM events WHERE sid=? AND eid=?", (parent, event)).fetchone():
                links[child]["event"] = event
    result = []
    pending = [root]
    seen = {root}
    for key in pending:
        item = {"session": key, "harness": nodes[key]}
        if key in links:
            item["parent"] = links[key]
        result.append(item)
        pending.extend(sorted(neighbors[key] - seen))
        seen.update(neighbors[key])
    return result


def show(db, sid: str, turn: int | None, text=False, limit=20) -> list[dict]:
    sid = resolve(db, sid)
    if turn is None:
        # Keep the opening prompt and last recorded assistant text per turn.
        select = """SELECT min(id) FROM events WHERE sid=? AND kind='prompt' GROUP BY turn
                    UNION SELECT max(id) FROM events WHERE sid=? AND kind='assistant_text' GROUP BY turn"""
        where, values = f"e.id IN ({select})", (sid, sid)
        detail = "substr(w.body,1,400)"
    else:
        where, values = "e.sid=? AND e.turn=?", (sid, turn)
        detail = "CASE WHEN e.kind IN ('tool_call','tool_result') THEN substr(w.body,1,2000) ELSE w.body END"
    rows = db.execute(f"""
        SELECT s.sid,s.harness,e.turn,e.eid,e.kind,e.capped,{detail if text else 'NULL'} AS excerpt
        FROM events e JOIN sessions s ON s.sid=e.sid JOIN words w ON w.rowid=e.id
        WHERE {where} ORDER BY e.id""", values)
    result = _group(rows, 1, text, limit if turn is None else None)
    if not result and turn is not None:
        raise SearchError("no searchable events in that turn")
    return result
