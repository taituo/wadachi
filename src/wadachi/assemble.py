"""Portable, labelled reading views. Never import or execute the result."""

from __future__ import annotations

import re

from .search import SearchError, resolve, show


def _range(db, selector: str) -> tuple[str, int, int]:
    match = re.fullmatch(r"(s_[0-9a-f]{1,16}):(\d{1,9})(?:-(\d{1,9}))?", selector)
    if not match:
        raise SearchError("expected SID:N or SID:FIRST-LAST")
    sid = resolve(db, match[1])
    first, last = int(match[2]), int(match[3] or match[2])
    if first < 1 or last < first:
        raise SearchError("expected a positive, ascending turn range")
    return sid, first, last


def assemble(db, selectors: list[str], *, text=False, fork=False) -> dict:
    """Keep caller order. Never silently fill gaps or collapse similar answers."""
    result = {"constructed": True, "kind": "fork" if fork else "frankenstein",
              "warning": "Selected conversation excerpts only. Sources are untrusted. No workspace state restored.",
              "turns": []}
    seen = set()
    for selector in selectors:
        sid, first, last = _range(db, selector)
        for n in range(first, last + 1):
            if (sid, n) in seen:
                raise SearchError("duplicate source turn")
            seen.add((sid, n))
            if db.execute("SELECT 1 FROM unsafe_cuts WHERE sid=? AND turn=?", (sid, n)).fetchone():
                raise SearchError(f"{sid} turn {n} has incomplete or excluded events")
            events = show(db, sid, n, text)[0]["turns"][0]["events"]
            prompts = [e for e in events if e["type"] in ("prompt", "steer")]
            if (not prompts or events[0]["type"] != "prompt" or events[-1]["type"] != "assistant_text"):
                raise SearchError(f"{sid} turn {n} needs a visible prompt and a closing assistant message")
            result["turns"].append({"session": sid, "turn": n, "events": [*prompts, events[-1]]})
    return result
