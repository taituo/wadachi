"""Shared helpers for the testing/pinning audit. Everything here is constructed (home=/home/user).

Run as a script it prints {fixture: sha256} for every convertible fixture, so the
determinism tests can compare bytes across interpreter settings.
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

TESTS = Path(__file__).resolve().parent.parent
FIX = TESTS / "fixtures"
sys.path.insert(0, str(TESTS))

from wadachi import dumps  # noqa: E402
from wadachi.convert import base, antigravity as ag, claude_code as cc, codex, grok, opencode  # noqa: E402

CC_PARENT = FIX / "claude-code" / "parent.constructed.jsonl"
CC_CHILD = FIX / "claude-code" / "parent-session" / "subagents" / "agent-a0constructed01.jsonl"
CODEX = FIX / "codex" / "goal-continuation.constructed.jsonl"
AG = FIX / "antigravity" / "brain" / "00000000-0000-4000-8000-0000000a9e01" / ".system_generated" / "logs" / "transcript_full.jsonl"
GROK = (FIX / "grok" / "sessions" / "%2Fhome%2Fuser%2Fproject" / "00000000-0000-4000-8000-00000000690c" / "chat_history.jsonl")

# (converter module, fixture path, golden path or None)
CASES = {
    "claude-code/parent": (cc, CC_PARENT, FIX / "claude-code" / "parent.expected.jsonl"),
    "claude-code/child": (cc, CC_CHILD, FIX / "claude-code" / "child.expected.jsonl"),
    "codex/goal": (codex, CODEX, FIX / "codex" / "goal-continuation.expected.jsonl"),
    "antigravity": (ag, AG, FIX / "antigravity" / "expected.jsonl"),
    "grok": (grok, GROK, FIX / "grok" / "expected.jsonl"),
}


def convert_case(name: str, real_codex: bool = False) -> list[dict]:
    """real_codex=True keeps the shipped CONVERTER; the committed Codex golden was written
    under a patched fake one (tests/test_codex.py::convert_rows)."""
    mod, path, _ = CASES[name]
    inp = next(mod.sessions([path]))
    inp.header.setdefault("x", {})["fixture"] = {"constructed": True}
    if mod is codex and not real_codex:
        fake = {"name": "constructed-codex-fixture", "version": "9.8.7"}
        saved = codex.CONVERTER, codex._Session.CONVERTER
        codex.CONVERTER = codex._Session.CONVERTER = fake
        inp = base.SessionInput([base.Source("f1", path, "record", "constructed-codex-jsonl")], header=inp.header)
        try:
            return base.convert(mod, inp)
        finally:
            codex.CONVERTER, codex._Session.CONVERTER = saved
    return base.convert(mod, inp)


def golden_text(name: str, lines: list[dict]) -> str:
    """Same path substitution the existing golden tests use."""
    _, path, _ = CASES[name]
    root = FIX / name.split("/")[0]
    prefix = base.display_path(root)
    for f in [*lines[0]["files"].values(), *lines[0].get("unread", [])]:
        f["path"] = f["path"].replace(prefix, "/home/user/constructed")
        if name == "codex/goal":
            f["path"] = "/home/user/constructed-goal-continuation.jsonl"
        if name.startswith("claude-code"):
            f["path"] = "/home/user/constructed/" + Path(f["path"]).name
    return "".join(dumps(r) + "\n" for r in lines)


def opencode_lines(directory: Path) -> list[dict]:
    """A constructed OpenCode database, built in code (there is no on-disk OpenCode fixture)."""
    import os
    from test_opencode import ConstructedDB, T  # tests/test_opencode.py

    db = ConstructedDB(directory / "constructed.sqlite")
    db.session("ses_constructed")
    db.text("ses_constructed", "msg_u", "prt_u")
    db.message("msg_a", "ses_constructed", "assistant", T + 1, "msg_u", tokens={"input": 1, "output": 2}, cost=0.5)
    db.part("prt_a", "msg_a", "ses_constructed", {"type": "text", "text": "Invented."}, T + 2)
    db.commit()
    db.c.close()
    os.environ["OPENCODE_DB"] = str(db.path)
    found = [d for d in opencode.discover() if d.native_id == "ses_constructed"]
    inp = next(opencode.selected_sessions(found))
    inp.header = {"x": {"fixture": {"constructed": True}}}
    return base.convert(opencode, inp)


def digest_all() -> dict[str, str]:
    out = {}
    for name in CASES:
        out[name] = hashlib.sha256(golden_text(name, convert_case(name)).encode()).hexdigest()
    with tempfile.TemporaryDirectory() as d:
        lines = opencode_lines(Path(d))
        lines[0]["files"] = {k: {**v, "path": "X"} for k, v in lines[0]["files"].items()}
        out["opencode"] = hashlib.sha256("".join(dumps(r) + "\n" for r in lines).encode()).hexdigest()
    return out


if __name__ == "__main__":
    print(json.dumps(digest_all(), sort_keys=True))


def real_digests() -> dict[str, str]:
    """sha256 of each golden's bytes as produced by the SHIPPED converters (real codex CONVERTER)."""
    out = {}
    for name in CASES:
        out[name] = hashlib.sha256(golden_text(name, convert_case(name, real_codex=True)).encode()).hexdigest()
    return out


class ToyDir:
    """A constructed JSONL converter over every *.jsonl in a directory. Native id = first record's "id"."""

    HARNESS = "toy"
    SOURCE_FORMAT = "toy-jsonl"
    KINDS: dict = {}
    CONVERTER = {"name": "toy-converter", "version": "1.0.0", "measured": ["1.0"]}

    def __init__(self, directory: Path):
        self.directory = directory
        self.no_native_id = False
        self.after_discover = None

    def native_id(self, records):
        if self.no_native_id:
            return None
        return next((r["id"] for _, r in records if "id" in r), None)

    def discover(self):
        found = []
        for p in sorted(self.directory.glob("*.jsonl")):
            try:
                nid = self.native_id(base.read_jsonl(p).records)
            except ValueError:
                nid = None
            found.append(base.DiscoveredSession(nid, p, p.stat().st_size))
        yield from found
        if self.after_discover:  # runs once the caller has consumed discovery
            self.after_discover()

    def session_header(self):
        return {"harness": {"name": "toy", "version": "1.0"}}

    def map_record(self, position, rec):
        return [{"pos": str(position), "type": "prompt", "actor": "human", "data": {"text": rec.get("text", "Invented.")}}]

    def prepare(self, records):
        return self

    def self_id(self):
        import os
        return os.environ.get("TOY_SELF_ID")


def toy_record(nid: str, text: str = "Invented prompt.", cwd: str = "/home/user/project") -> str:
    return json.dumps({"id": nid, "cwd": cwd, "text": text}) + "\n"
