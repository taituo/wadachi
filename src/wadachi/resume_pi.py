"""Pi, Pi Durable and Pi Roam as targets of `wadachi resume`. All three keep the same messages.

Pi's session file is documented (docs/session-format.md of its package). The
other two are written with Pi Durable's own API, through pi_durable.mjs.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

from .resume import ResumeError, View, _jsonl, _ms, _now, _object, _runs, _timed, _tool_name, _write

USAGE = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 0,
         "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0}}


def agent_dir() -> Path:
    return Path(os.environ.get("PI_CODING_AGENT_DIR", str(Path.home() / ".pi/agent"))).expanduser()


def chosen_model(name: str | None) -> dict | None:
    """The named model, else the one Pi starts with."""
    if name:
        provider, slash, model = name.partition("/")
        if not (provider and slash and model):
            raise ResumeError(f"Pi needs a model as provider/model, not {name!r}")
        return {"provider": provider, "modelId": model}
    try:
        settings = json.loads((agent_dir() / "settings.json").read_bytes())
        found = {"provider": settings["defaultProvider"], "modelId": settings["defaultModel"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return found if all(isinstance(v, str) and v for v in found.values()) else None


def messages(view: View) -> list[tuple[dict, str, bool]]:
    """Pi's messages (docs/message-types.md of its package), each with its time and whether a person wrote it."""
    def assistant(content, stop, t):
        return {"role": "assistant", "content": content, "api": "wadachi", "provider": "wadachi", "model": "imported",
                "usage": USAGE, "stopReason": stop, "timestamp": _ms(t)}, t, False

    out = []
    for run in _runs(_timed(view)):
        item, t = run[0]
        if item.kind == "call":
            out.append(assistant([{"type": "toolCall", "id": i.call_id, "name": _tool_name(i.tool),
                                   "arguments": _object(i.args)} for i, _ in run], "toolUse", t))
            out += [({"role": "toolResult", "toolCallId": i.call_id, "toolName": _tool_name(i.tool),
                      "content": [{"type": "text", "text": i.result}], "isError": i.failed, "timestamp": _ms(at)}, at, False)
                    for i, at in run]
        elif item.kind == "user":
            out.append(({"role": "user", "content": [{"type": "text", "text": item.text}], "timestamp": _ms(t)}, t, item.human))
        else:
            out.append(assistant([{"type": "text", "text": item.text}], "stop", t))
    return out


def to_pi(view: View, cwd: Path, model: str | None) -> list[str]:
    now, sid = _now(), str(uuid.uuid4())
    rows: list[dict] = [{"type": "session", "version": 3, "id": sid, "timestamp": now, "cwd": str(cwd)}]
    parent = None

    def add(typ, t, **fields):
        nonlocal parent
        me = f"{len(rows):08x}"
        rows.append({"type": typ, "id": me, "parentId": parent, "timestamp": t, **fields})
        parent = me

    for message, t, _ in messages(view):
        add("message", t, message=message)
    # Pi goes on with the model it finds last on the path. Without one it chooses, and says so.
    chosen = chosen_model(model)
    if chosen:
        add("model_change", now, **chosen)
    add("session_info", now, name=view.title)
    named = os.environ.get("PI_CODING_AGENT_SESSION_DIR")
    folder = "--" + re.sub(r"[/\\:]", "-", re.sub(r"^[/\\]", "", str(cwd))) + "--"
    root = Path(named).expanduser() if named else agent_dir() / "sessions" / folder
    _write(root / f"{now.replace(':', '-').replace('.', '-')}_{sid}.jsonl", _jsonl(rows))
    return ["pi", "--session", sid]


def _durable(view: View, file: Path, kind: str, cwd: Path, model: dict | None = None) -> None:
    node = shutil.which("node")
    if node is None:
        raise ResumeError("node is not installed: Pi Durable's own API writes the conversation")
    folders = [cwd / "node_modules"]
    npm = shutil.which("npm")
    if npm:
        top = subprocess.run([npm, "root", "-g"], capture_output=True, text=True, timeout=60).stdout.strip()
        if top:
            folders += [Path(top), Path(top) / "@earendil-works/pi-roam/node_modules"]
    modules = next((p for p in folders if (p / "@earendil-works/pi-durable/package.json").is_file()), None)
    if modules is None:
        raise ResumeError("@earendil-works/pi-durable is not installed in --cwd or globally")
    run = subprocess.run([node, "--disable-warning=ExperimentalWarning", str(Path(__file__).with_name("pi_durable.mjs")),
                          str(file), kind, str(modules)], capture_output=True, text=True, timeout=120,
                         input=json.dumps({"messages": [{"message": m, "human": human} for m, _, human in messages(view)],
                                           "model": model}, ensure_ascii=False))
    if run.returncode != 0:
        raise ResumeError("Pi Durable did not take the conversation: " + run.stderr.strip()[-600:])


def to_pi_durable(view: View, cwd: Path, model: str | None, store: Path) -> str:
    """Pi Durable is a library: the result is a storage file for the program that uses it."""
    file = (store / "handoff" / f"{view.header['id']}-{uuid.uuid4().hex[:8]}.sqlite").absolute()
    _write(file, "")  # claims the name, private from the start
    try:
        _durable(view, file, "sqlite", cwd, chosen_model(model))
    except ResumeError:
        file.unlink()
        raise
    return str(file)


def roam_store(into: str) -> Path:
    """A Pi Roam session's store: its path, or the session's id under this machine's Pis."""
    path = Path(into).expanduser()
    if not path.is_file():
        if not re.fullmatch(r"[0-9a-f-]{36}", into):
            raise ResumeError(f"{into}: no such store, and not a Pi Roam session id")
        data = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share")))
        roots = [data / "pi/pis", Path.home() / "Library/Application Support/Pi/pis"]
        found = [p for root in roots for p in root.glob(f"*/workers/{into}/store.sqlite")]
        if len(found) != 1:
            raise ResumeError(f"{into}: {len(found)} Pi Roam sessions on this machine have this id")
        path = found[0]
    if path.with_name(path.name + "-wal").exists():
        # A clean close removes it. Two writers would damage the session.
        raise ResumeError("this session's Pi is running: stop it first (pi-roam stop), and start it again afterwards")
    return path


def to_pi_roam(view: View, cwd: Path, into: str | None) -> str:
    """Pi Roam makes its sessions itself, so the conversation goes into one it has made."""
    if into is None:
        raise ResumeError("make a session in Pi Roam, then name it with --into (the last id in its address)")
    path = roam_store(into)
    _durable(view, path, "roam", cwd)
    return str(path)
