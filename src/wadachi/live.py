"""Which coding agents are open in Rex right now, where, and in which session.

A harness's own files hold what was said. They do not hold where it ran: that is
known only while the agent is open, so `wadachi open --save` notes it once a minute.
The log is an index beside the store, never part of a session record.

A session id is never guessed. If none can be read for certain it is null.
Prompts, keys and other arguments are never written: only the flags in KEEP are.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
# program name -> harness, as in converters
PROGRAMS = {"codex": "codex", "opencode": "opencode", "agy": "antigravity",
            "claude": "claude-code", "grok": "grok", "pi": "pi"}
IDS = {"codex": UUID, "claude-code": UUID, "antigravity": UUID, "opencode": r"ses_[A-Za-z0-9]{10,40}"}
# How each program is told which session to continue. Arguments are joined with NUL.
ASKED = {"codex": r"(?:^|\0)resume\0", "opencode": r"\0(?:-s\0|--session[\0=])",
         "antigravity": r"\0--(?:conversation|resume)[\0=]", "claude-code": r"\0(?:--resume[\0=]|-r\0)"}
REOPEN = {"codex": lambda i: ["codex", "resume", i], "opencode": lambda i: ["opencode", "-s", i],
          "antigravity": lambda i: ["agy", f"--conversation={i}"], "claude-code": lambda i: ["claude", "--resume", i]}
KEEP = {"codex": ("-s", "--sandbox", "-a", "--ask-for-approval", "-m", "--model"),
        "opencode": ("-m", "--model"), "antigravity": ("--mode", "--model", "--settings"),
        "claude-code": ("--model", "--permission-mode")}
SPINNER = "".join(map(chr, range(0x2800, 0x2900))) + " "   # braille frames shown while it works
FORGET = 7 * 24 * 3600   # an agent lost longer ago than this is no longer called missing
APP = "Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/Rex Server.app/Contents/MacOS/rex"


class RexError(ValueError):
    """Rex did not answer, or not completely."""


class RexDown(RexError):
    """The server itself did not answer."""


class RexMissing(RexError):
    """There is no rex command on this machine."""


def log_path() -> Path:
    return Path(os.environ.get("WADACHI_OPEN", str(Path.home() / ".wadachi/open"))).expanduser() / "log.jsonl"


def rex_command() -> str:
    """launchd and systemd start programs with a short PATH, so the usual places are tried too."""
    if named := os.environ.get("WADACHI_REX"):
        return named
    if found := shutil.which("rex"):
        return found
    for path in (Path.home() / ".local/bin/rex", Path("/opt/homebrew/bin/rex"), Path("/usr/local/bin/rex"),
                 Path.home() / APP):
        if os.access(path, os.X_OK):
            return str(path)
    raise RexMissing("cannot find the rex command; set WADACHI_REX to its path")


def _env() -> dict[str, str]:
    # A caller inside Rex may point at another server; this is always about this machine's own.
    env = {k: v for k, v in os.environ.items() if not k.startswith("REX_")}
    runtime = f"/run/user/{os.getuid()}"
    if "XDG_RUNTIME_DIR" not in env and os.path.isdir(runtime):
        env["XDG_RUNTIME_DIR"] = runtime
    return env


def rex(*args: str) -> dict:
    # Without --autostart=false a look at a stopped server would start an empty one.
    try:
        run = subprocess.run([rex_command(), "--autostart=false", *args], capture_output=True, text=True,
                             timeout=20, env=_env())
        if run.returncode == 0:
            data = json.loads(run.stdout or "{}")
            if isinstance(data, dict):
                return data
    except (RexMissing, FileNotFoundError, PermissionError):
        raise RexMissing("cannot run the rex command; set WADACHI_REX to its path") from None
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    raise RexError(f"rex {args[0]} did not answer")


def parse_procargs(data: bytes) -> list[str]:
    """macOS's KERN_PROCARGS2: argc, the program's path, padding, then argc arguments, then the environment."""
    if len(data) < 4:
        return []
    argc = struct.unpack("=i", data[:4])[0]
    end = data.find(b"\0", 4)
    if argc < 1 or end < 0:
        return []
    while end < len(data) and data[end] == 0:
        end += 1
    parts = data[end:].split(b"\0")
    return [p.decode(errors="replace") for p in parts[:argc]] if len(parts) >= argc else []


def argv_of(pid: int | None) -> list[str]:
    if not pid:
        return []
    if sys.platform != "darwin":
        try:
            data = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            return []
        return [a.decode(errors="replace") for a in data.split(b"\0")[:-1]]
    # ps joins the arguments with spaces, and a prompt could then pass for a flag.
    libc = ctypes.CDLL(None, use_errno=True)
    mib, size = (ctypes.c_int * 3)(1, 49, pid), ctypes.c_size_t(1 << 20)   # CTL_KERN, KERN_PROCARGS2
    buf = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, ctypes.c_size_t(0)) != 0:
        return []
    return parse_procargs(buf.raw[:size.value])


def harness_of(process: dict, argv: list[str]) -> str | None:
    # The second argument is for programs that a runtime such as node runs.
    for name in (process.get("name"), process.get("invoked_path"), process.get("argv0"), *argv[:2]):
        if found := PROGRAMS.get(os.path.basename(name or "").removesuffix(".exe")):
            return found
    return None


def _json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _note(block_id: str) -> dict:
    """What a plugin inside the agent wrote for its block: {"agent", "pid", "session"}."""
    name = f"{block_id.split(':')[-1]}.json"
    runtime = _env().get("XDG_RUNTIME_DIR")
    places = [log_path().parent / "blocks"] + ([Path(runtime) / "wadachi-avoimet"] if runtime else [])
    return next((d for p in places if (d := _json(p / name))), {})


def _codex_titled(title: str) -> str | None:
    """Codex's terminal title is 'thread name | folder'. It counts only if one thread has that name."""
    name = title.rpartition(" | ")[0].lstrip(SPINNER)
    if not name:
        return None
    last = {}
    for home in Path.home().glob(".codex*"):
        try:
            with open(home / "session_index.jsonl", encoding="utf-8") as stream:
                for line in stream:
                    row = json.loads(line)
                    last[row["id"]] = row.get("thread_name")
        except (OSError, ValueError, KeyError, TypeError):
            continue
    ids = [i for i, n in last.items() if n == name]
    return ids[0] if len(ids) == 1 else None


def session_of(harness: str, pid: int | None, block_id: str, title: str, argv: list[str]) -> tuple[str | None, str | None]:
    """(native session id, how it is known). The id an agent was started with comes last: it may have moved on."""
    pattern = IDS.get(harness)
    if not pattern:
        return None, None
    note = _note(block_id)
    if pid and note.get("pid") == pid and PROGRAMS.get(note.get("agent")) == harness \
            and re.fullmatch(pattern, str(note.get("session"))):
        return note["session"], "program"
    if harness == "claude-code" and pid:
        for home in Path.home().glob(".claude*"):
            own = _json(home / "sessions" / f"{pid}.json")
            if own.get("pid") == pid and re.fullmatch(pattern, str(own.get("sessionId"))):
                return own["sessionId"], "program"
    if harness == "codex" and (found := _codex_titled(title)):
        return found, "title"
    if match := re.search(f"{ASKED[harness]}({pattern})(?:\\0|$)", "\0".join(argv)):
        return match[1], "command"
    return None, None


def _codex_cwd(ident: str) -> str | None:
    for path in Path.home().glob(f".codex*/sessions/*/*/*/rollout-*{ident}.jsonl"):
        try:
            with open(path, encoding="utf-8") as stream:
                return json.loads(stream.readline())["payload"]["cwd"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def kept_flags(harness: str, argv: list[str]) -> list[str]:
    out, n = [], 0
    while n < len(argv):
        name, joined, _ = argv[n].partition("=")
        if argv[n] == "--":
            break
        if name in KEEP.get(harness, ()):
            step = 1 if joined else 2
            out += argv[n:n + step]
            n += step
        else:
            n += 1
    return out


def _look(session: dict, block: dict) -> dict | None:
    sid, bid = session["session_id"], block["block_id"]

    def ask(what):
        return rex("block", "call", "-s", sid, "-b", bid, what)

    process = ask("process").get("foreground") or {}
    pid = process.get("pid")
    argv = argv_of(pid)
    harness = harness_of(process, argv)
    if harness is None:
        return None
    title = ask("title").get("title") or ""
    records = ask("program_status").get("records") or []
    root = next((r for r in records if not r.get("id")), {})
    ident, known = session_of(harness, pid, bid, title, argv)
    cwd = process.get("cwd") or (_codex_cwd(ident) if harness == "codex" and ident else None)
    label = block.get("label")
    return {"name": label if label and label != "shell" else session.get("label") or sid, "harness": harness,
            "session": ident, "known_by": known, "cwd": cwd, "flags": kept_flags(harness, argv),
            "rex": {"session": sid, "window": block.get("window_id"), "block": bid},
            "state": root.get("state")}


def snapshot() -> dict:
    """The server and every agent open in it. Raises RexError rather than leave out an agent it could not read."""
    try:
        server = rex("server", "status", "--json")
    except RexMissing:
        raise
    except RexError as err:
        raise RexDown(str(err)) from None
    jobs, agents = [], []
    with ThreadPoolExecutor(8) as pool:
        for session in rex("ls", "--json").get("sessions") or []:
            try:
                blocks = rex("block", "ls", "-s", session["session_id"], "--json").get("blocks") or []
            except RexError:
                if any(s["session_id"] == session["session_id"] for s in rex("ls", "--json").get("sessions") or []):
                    raise
                continue   # it closed while we looked
            jobs += [(session, b, pool.submit(_look, session, b)) for b in blocks
                     if b.get("flavor", "").startswith("com.superlogical.terminal")]
        for session, block, job in jobs:
            try:
                found = job.result()
            except RexError:
                if _still_there(session, block):
                    raise
                continue
            if found:
                agents.append(found)
    seen: dict[str, int] = {}
    for agent in agents:
        n = seen[agent["name"]] = seen.get(agent["name"], 0) + 1
        if n > 1:
            agent["name"] += f"#{n}"
    return {"t": int(time.time()), "host": os.uname().nodename,
            "server": {"host_id": server.get("host_id"), "instance": server.get("instance_id"),
                       "started": server.get("started_at")},
            "open": agents}


def _still_there(session: dict, block: dict) -> bool:
    try:
        blocks = rex("block", "ls", "-s", session["session_id"], "--json").get("blocks") or []
    except RexError:
        return any(s["session_id"] == session["session_id"] for s in rex("ls", "--json").get("sessions") or [])
    return any(b["block_id"] == block["block_id"] for b in blocks)


def rex_sessions(block_id: str | None = None) -> tuple[dict[str, set[str]], int]:
    """Native session ids by harness, and how many open agents have no id that can be read."""
    selected: dict[str, set[str]] = {}
    unknown = 0
    for agent in snapshot()["open"]:
        if block_id is not None and agent["rex"]["block"] != block_id:
            continue
        if agent["session"]:
            selected.setdefault(agent["harness"], set()).add(agent["session"])
        else:
            unknown += 1
    return selected, unknown


# The log: a line when the set of open agents changes, when the server is another run of Rex,
# and when Rex stops answering.

def history(path: Path | None = None) -> list[dict]:
    rows = []
    try:
        with open(path or log_path(), encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue   # a line cut short by a crash
                if isinstance(row, dict) and isinstance(row.get("t"), int):
                    rows.append(row)
    except OSError:
        pass
    return rows


def _append(row: dict) -> None:
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "r+b") as stream:
        size = stream.seek(0, os.SEEK_END)
        cut = size and os.pread(stream.fileno(), 1, size - 1) != b"\n"   # keep a line cut short apart from this one
        stream.write((b"\n" if cut else b"") + json.dumps(row, ensure_ascii=False, sort_keys=True).encode() + b"\n")


def _slim(agents: list[dict]) -> list[dict]:
    # What an agent is doing changes all the time and is not a change of what is open.
    return sorted(({k: v for k, v in a.items() if k != "state"} for a in agents), key=lambda a: a["rex"]["block"])


def save(now: dict) -> bool:
    row = {**now, "open": _slim(now["open"])}
    last = next(iter(history()[-1:]), {})
    if last.get("open") == row["open"] and last.get("server") == row["server"]:
        return False
    _append(row)
    return True


def save_down() -> bool:
    last = next(iter(history()[-1:]), {})
    if last.get("down"):
        return False
    _append({"t": int(time.time()), "host": os.uname().nodename, "down": True})
    return True


def _who(agent: dict):
    return agent["session"] or (agent["name"], agent["harness"], agent["cwd"])


def missing(now: list[dict], rows: list[dict], at: float | None = None) -> list[dict]:
    """Agents that went away with a run of Rex and have not been seen since, and the last ones this run had.

    What was closed while others stayed open was closed on purpose and is not missing.
    """
    at = time.time() if at is None else at
    lost: dict = {}
    current, last_t = {}, 0
    instance = None
    for row in rows:
        if "open" not in row:
            continue
        run = (row.get("server") or {}).get("instance")
        if run != instance:
            lost.update({who: (last_t, a) for who, a in current.items()})
            current, instance = {}, run
        for agent in row["open"]:
            lost.pop(_who(agent), None)
        # A server that is stopping loses its agents one by one: an empty set does not replace the last one.
        if row["open"]:
            current = {_who(a): a for a in row["open"]}
        last_t = row["t"]
    lost.update({who: (last_t, a) for who, a in current.items()})
    here = {_who(a) for a in now}
    return [a for who, (t, a) in lost.items() if who not in here and at - t < FORGET]


def reopen_command(agent: dict) -> list[str] | None:
    make = REOPEN.get(agent["harness"])
    return make(agent["session"]) + agent["flags"] if make and agent["session"] else None


def reopen(agent: dict) -> bool:
    command = reopen_command(agent)
    if command is None or not agent["cwd"] or not os.path.isdir(agent["cwd"]):
        return False
    run = subprocess.run([rex_command(), "new", agent["name"], "-c", agent["cwd"], "--", *command],
                         env=_env(), stdout=subprocess.DEVNULL, timeout=30)
    return run.returncode == 0


def parse_time(text: str) -> float:
    for form in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return time.mktime(time.strptime(text, form))
        except ValueError:
            continue
    raise ValueError("a time is written as 'YYYY-MM-DD HH:MM'")
