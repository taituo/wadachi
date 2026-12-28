"""A page to drop exported web chats on: `wadachi drop`. See docs/drop.md.

One person's page. It listens on loopback, behind a tunnel or proxy that adds
HTTPS. A device signs in with a link that works once; only hashes of links and
sign-ins are kept. What is dropped is kept as it came, then converted.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

from . import dumps
from .convert import base, web_chat
from .dump import guard_store
from .resume import TARGETS

MAX_BODY = 64 << 20
MAX_UNPACKED = 256 << 20
SESSION_DAYS = 180
COOKIE = "__Host-wadachi"
SHOWN_TARGETS = [t for t in ("claude-code", "codex", "opencode", "grok", "agy", "pi", "text") if t in TARGETS]


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Doors:
    """Who may come in: one-time links and signed-in devices, as hashes with an end time, in one private file."""

    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _state(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        with os.fdopen(fd, "r+") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)  # the command and the server both write
            state = json.loads(stream.read() or "{}")
            now = time.time()
            for kind in ("links", "devices"):
                state[kind] = {k: v for k, v in state.get(kind, {}).items() if v > now}
            yield state
            stream.seek(0)
            stream.truncate()
            json.dump(state, stream)

    def link(self, minutes: float) -> str:
        token = secrets.token_urlsafe(32)
        with self._state() as state:
            state["links"][_hash(token)] = time.time() + minutes * 60
        return token

    def enter(self, token: str) -> str | None:
        """A device's sign-in for a link, which is then used up."""
        with self._state() as state:
            if state["links"].pop(_hash(token), None) is None:
                return None
            device = secrets.token_urlsafe(32)
            state["devices"][_hash(device)] = time.time() + SESSION_DAYS * 86400
            return device

    def knows(self, device: str | None) -> bool:
        if not device:
            return False
        with self._state() as state:
            return _hash(device) in state["devices"]

    def leave(self, device: str) -> None:
        with self._state() as state:
            state["devices"].pop(_hash(device), None)


# Keeping what was dropped


def _summary(lines: list[dict]) -> dict:
    header, events = lines[0], lines[1:]
    said = [e for e in events if e["type"] in ("prompt", "assistant_text")]
    export = (header.get("raw") or {}).get("export") or {}
    first = next((e["data"].get("text") for e in said if e["type"] == "prompt" and e["data"].get("text")), "")
    times = [e["t"] for e in said if "t" in e]
    return {"id": header["id"], "from": header["harness"]["name"],
            "title": " ".join(str(export.get("title") or first).split())[:120] or header["id"],
            "messages": len(said), "lost": sum(bool(e["data"].get("text_truncated")) for e in said),
            "incomplete": bool(header["files"]["f1"].get("truncated")), "last": max(times, default=None),
            # What the page draws: who, how much, and whether it is lost.
            "track": [[int(e["type"] == "assistant_text"), len(e["data"].get("text") or ""),
                       int(bool(e["data"].get("text_truncated")))] for e in said[:400]]}


def keep(store: Path, name: str, data: bytes) -> dict:
    """The dropped bytes first, whatever they are: there may be no second try. Then the conversations in them."""
    digest = hashlib.sha256(data).hexdigest()
    name = re.sub(r"[^\w. -]", "_", Path(name).name).strip(". ")[-100:] or "dropped.txt"
    if not name.lower().endswith((".zip", ".md", ".jsonl", ".json", ".txt")):
        name += ".txt"
    folder = store / "raw" / digest
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    source = next((p for p in folder.iterdir() if p.is_file()), None)
    if source is None:
        source = folder / name
        partial = folder.with_name(digest + ".part")
        partial.write_bytes(data)
        os.replace(partial, source)
    try:
        converted = [base.convert(web_chat, s) for s in web_chat.sessions([source])]
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OSError, NotImplementedError, RuntimeError) as err:
        reason = str(err).replace(str(source), "the file")[:300]
        return {"kept": True, "sessions": [], "reason": reason or type(err).__name__}
    found = []
    for lines in converted:
        out = store / "sessions" / f"{lines[0]['id']}.jsonl"
        text = "".join(dumps(line) + "\n" for line in lines)
        out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        old = out.read_text(encoding="utf-8") if out.exists() else None
        if old != text:
            if old is not None:  # an earlier export of the same chat stays too
                aside = store / "older" / f"{out.stem}.{hashlib.sha256(old.encode()).hexdigest()[:12]}.jsonl"
                aside.parent.mkdir(exist_ok=True, mode=0o700)
                if not aside.exists():
                    os.link(out, aside)
            partial = out.with_suffix(".part")
            partial.write_text(text, encoding="utf-8", newline="\n")
            os.replace(partial, out)
        found.append(_summary(lines) | {"was": "new" if old is None else "same" if old == text else "updated"})
    return {"kept": True, "sessions": found}


def recent(store: Path, count: int = 20) -> list[dict]:
    paths = sorted((store / "sessions").glob("s_*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:count]
    return [_summary([json.loads(line) for line in p.read_text(encoding="utf-8").splitlines()])
            | {"dropped": int(p.stat().st_mtime)} for p in paths]


# The page


def _handler(store: Path, doors: Doors, host: str | None, port: int, command: str):
    page = Path(__file__).with_name("drop.html").read_text(encoding="utf-8")
    prompt = Path(__file__).with_name("export_prompt.txt").read_text(encoding="utf-8")
    origins = [f"https://{host}"] if host else [f"http://127.0.0.1:{port}", f"http://localhost:{port}"]
    hosts = [o.split("://", 1)[1] for o in origins]
    cookie = COOKIE if host else "wadachi"  # a __Host- cookie needs HTTPS
    writing = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "wadachi", ""
        timeout = 120

        def log_message(self, format, *args):
            pass  # no addresses, names or links in a log

        def device(self) -> str | None:
            for part in self.headers.get("Cookie", "").split(";"):
                name, _, value = part.strip().partition("=")
                if name == cookie:
                    return value
            return None

        def answer(self, code: int, body: bytes, kind: str, **headers: str) -> None:
            self.send_response(code)
            for name, value in {"Content-Type": kind, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                                "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                                "X-Robots-Tag": "noindex", **{k.replace("_", "-"): v for k, v in headers.items()}}.items():
                self.send_header(name, value)
            if host:
                self.send_header("Strict-Transport-Security", "max-age=31536000")
            self.end_headers()
            self.wfile.write(body)

        def json(self, code: int, value, **headers: str) -> None:
            self.answer(code, json.dumps(value, ensure_ascii=False).encode(), "application/json; charset=utf-8", **headers)

        def do_GET(self):
            if self.headers.get("Host") not in hosts:
                return self.json(421, {"error": "unknown host"})
            if host and self.headers.get("X-Forwarded-Proto") == "http":
                return self.answer(301, b"", "text/plain", Location=origins[0] + "/")
            inside = doors.knows(self.device())
            if self.path == "/":
                nonce = secrets.token_urlsafe(16)
                known = {"in": inside}
                if inside:
                    known |= {"command": command, "targets": SHOWN_TARGETS, "prompt": prompt}
                data = json.dumps(known).replace("<", "\\u003c")
                policy = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self'; "
                          "img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
                return self.answer(200, page.replace("{{nonce}}", nonce).replace("{{data}}", data).encode(),
                                   "text/html; charset=utf-8", Content_Security_Policy=policy)
            if self.path == "/api/recent" and inside:
                return self.json(200, recent(store))
            self.json(404 if inside else 401, {"error": "nothing here"})

        def do_POST(self):
            self.close_connection = True
            # Another site's page can send neither this header nor this origin.
            if (self.headers.get("Host") not in hosts or self.headers.get("Origin") not in origins
                    or self.headers.get("X-Wadachi") != "drop"):
                return self.json(403, {"error": "not from this page"})
            try:
                size = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self.json(411, {"error": "no length"})
            entering = self.path == "/api/enter"
            device = self.device()
            if not entering and not doors.knows(device):
                return self.json(401, {"error": "signed out"})
            if not 0 <= size <= (1000 if entering else MAX_BODY):
                return self.json(413, {"error": f"over {MAX_BODY >> 20} MB"})
            body = self.rfile.read(size)
            if len(body) != size:
                return self.json(400, {"error": "cut off on the way"})
            if entering:
                new = doors.enter(body.decode("ascii", "replace"))
                if new is None:
                    return self.json(401, {"error": "this link is used or too old"})
                secure = "; Secure" if host else ""
                return self.json(200, {}, Set_Cookie=f"{cookie}={new}; Path=/; HttpOnly; SameSite=Strict{secure}; "
                                                     f"Max-Age={SESSION_DAYS * 86400}")
            if self.path == "/api/drop":
                if not body.strip():
                    return self.json(400, {"error": "nothing in it"})
                with writing:
                    return self.json(200, keep(store, unquote(self.headers.get("X-Name", "")), body))
            if self.path == "/api/link":
                return self.json(200, {"link": f"{origins[0]}/#{doors.link(10)}"})
            if self.path == "/api/leave":
                doors.leave(device)
                return self.json(200, {})
            self.json(404, {"error": "nothing here"})

    return Handler


def serve(store: Path, state: Path, listen: str, host: str | None, command: str | None) -> None:
    store = store.expanduser().absolute()
    guard_store(store, False)
    os.umask(0o077)
    web_chat.MAX_UNPACKED = MAX_UNPACKED
    address, _, port = listen.rpartition(":")
    if address not in ("127.0.0.1", "localhost"):
        raise ValueError("drop listens on this machine only: put a tunnel or an HTTPS proxy before it")
    command = command or f"wadachi resume {{id}} --to {{target}} --store {base.display_path(store)}"
    server = ThreadingHTTPServer((address, int(port)), _handler(store, Doors(state), host, int(port), command))
    server.daemon_threads = True
    print(f"wadachi drop on http://{address}:{port}, for {host or 'this machine'}", flush=True)
    server.serve_forever()
