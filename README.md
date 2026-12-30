# wadachi

<p align="center"><img src="docs/wadachi.png" alt="Two wheel ruts curving across open ground" width="320"></p>

轍 *wadachi*: the ruts a wheel leaves in a road. The route that was actually
taken, not the one that was planned.

Wadachi is one record format for coding agent sessions from any harness:
Claude Code, Codex, OpenCode, Antigravity, Kiro and others. Convert their
session files into it once, and every tool and every agent reads them the same
way.

It keeps what happened and where each fact came from. It summarises nothing.
Summaries are cheap to make when someone asks a question; a lost detail cannot
be made at all.

Why this is not just observability, and what forged histories, poisoned
records, learning and dreaming have to do with it: [WHY.md](WHY.md).

## The rules

1. The harness's raw files are the truth. A wadachi record is a derived view,
   rebuilt from them at any time, byte for byte the same.
2. Never invent. A value that was not recorded is left out.
3. Every event points to the source and position it was read from.
4. A value inferred by a rule says so; everything else was read.
5. Interpretations, classifications and summaries live in separate annotation
   layers, each marked as computed, human or model-written.

## What it looks like

```
sessions/s_e6468e8dce041668.jsonl         header line, then one event per line
annotations/digest/s_e6468e8dce041668.jsonl
```

```json
{"actor":"tool","data":{"call_id":"tooluse_17","exit_code":1,"kind":"shell","status_as_recorded":"success","text":"test result: FAILED. 41 passed; 1 failed","tool":"execute_bash"},"id":"e_b9dd42b7a14e6f4a","of":"e_c39b7d9d395c0886","seq":2,"src":"f1:2412","turn":1,"type":"tool_result","x":{"kiro":{"credits":"0.42"}}}
```

A shell call that failed, which the harness recorded as a success. Both are
kept, side by side.

Each turn also gets a digest: one line, computed, never written by a model.

```
t1 h67 r1 e1 s1!1 q1 a1 ^1 2m9s @/home/user/work/ksess/src/parse.rs
```

Turn 1: a human prompt of 67 characters, one read, one edit, one shell call
that failed, one search, one subagent, one correction from the human while the
agent worked, two minutes nine seconds, and the one path its edit named.

## In this repository

| Path | What |
|---|---|
| [`WHY.md`](WHY.md) | why the format exists, and what it is not |
| [`SPEC.md`](SPEC.md) | the format, version 0.1 (draft) |
| [`src/wadachi/schemas/`](src/wadachi/schemas/) | JSON Schemas for session lines and annotation lines |
| [`src/wadachi/`](src/wadachi/) | reference tools: validation, digests, ids, canonical JSON |
| [`examples/store/`](examples/store/) | three sessions: interactive, its subagent, and a headless run |
| [`conformance/`](conformance/) | files a validator must accept, and files it must reject with a named error |
| [`skills/wadachi/`](skills/wadachi/SKILL.md) | skill for agents that read, search, cite and annotate records |
| [`skills/wadachi-adapter/`](skills/wadachi-adapter/SKILL.md) | skill and converter template for supporting a new harness |
| [`skills/agent-sandbox/`](skills/agent-sandbox/SKILL.md) | skill for running agent CLIs sandboxed, with logins moved in and versions pinned |
| [`skills/wadachi-resume/`](skills/wadachi-resume/SKILL.md) | skill for continuing a conversation here or in another CLI |
| [`prompts/`](prompts/README.md) | prompts to copy: have a web chat export itself |
| [`sandbox/`](sandbox/README.md) | bubblewrap runner, pinned image and Kubernetes check for the agent CLIs |
| [`adapters/`](adapters/) | what is known about each harness's records and hooks, and how sure it is |
| [`docs/containers.md`](docs/containers.md) | keeping transcripts from sandboxes and containers, custom homes, pinned versions |

## Use

```sh
pip install git+https://github.com/taituo/wadachi

wadachi validate examples/store
wadachi digest examples/store/sessions/s_e6468e8dce041668.jsonl

wadachi convert claude-code --list
wadachi dump --harness claude-code
wadachi convert codex --list
wadachi dump --harness codex
wadachi convert opencode --list
wadachi dump --harness opencode
wadachi dump --self --keep-raw

wadachi resume s_e6468e8dce041668 --store examples/store --to codex
wadachi resume chatgpt-export.zip --to claude-code
```

`resume` continues a recorded session, or an exported web chat, in Claude Code,
Codex, OpenCode, Grok, Antigravity, Pi, Pi Durable or Pi Roam: [`docs/resume.md`](docs/resume.md).
`drop` serves a page of your own to drop web chats on: [`docs/drop.md`](docs/drop.md).

`dump` discovers sessions and skips unchanged source hashes. Its store defaults
to `$WADACHI_STORE` or `~/.wadachi/store`. `--from-herdr` selects the session ids
in Herdr's live snapshot. It prints counts, never session content. New and
replaced session files are written atomically with mode 0600. A store
inside a git working tree requires `--allow-inside-git`.

Python 3.10 or later; the only dependency is `jsonschema`. Everything the
skills describe also works with `jq` and `grep`.

## Find and read sessions

After `dump`, search this machine's Claude Code, Codex and OpenCode records.
Run `dump` again to pick up native changes. Both commands refresh their index
of the converted store automatically and accept `--store DIR`.

```sh
wadachi find                                      # newest sessions first
wadachi find parser --harness codex --since 7d
wadachi find --exact build --project myrepo --path src/
wadachi show s_e646                               # unique session prefix
wadachi show s_e646 1 --json --text               # one turn with excerpts
```

Words match prefixes by default, ignoring case and preserving Finnish letters.
Punctuation separates words. If no single event matches all words, search
tries them across one turn. Results show the best three turns per session
(`--per-session`), two events per turn and totals before these cuts.
`--limit` counts sessions (default 10). Use `--include-current` to include
the caller when its session ID is known.

`show SID` gives the prompt and last assistant text for up to 20 turns
(change with `--limit`). `show SID N` gives the masked conversation in turn
N with commands and results capped at 2,000 characters per event.

`--project` matches part of the working directory and `--path`
part of a recorded event path, both case sensitive. `--since` (inclusive)
and `--until` (exclusive) take UTC dates, timestamps with zones or ages in
hours, days or weeks. Missing event times fall back to the session start.

At a terminal you see masked text. Pipes, detected agent shells and
`--json` give JSON references only unless you add `--text`. The view covers prompts,
steers, assistant text, commands, recorded paths and tool results (capped
at 2,000 characters). It omits events or sessions marked secret or noisy.
A malformed record or privacy layer excludes its session and increments
the skipped count on stderr. Pattern masking can miss credentials. Treat excerpts and the disposable
0600 index in `$XDG_DATA_HOME/wadachi/search` (default
`~/.local/share/wadachi/search`) as private. Search needs SQLite FTS5.
For compressed records install the `zstd` extra.

To measure relevance, keep a private UTF-8 file outside the repository with
one query, a tab and its full expected session ID per line. From the checkout,
`PYTHONPATH=src python3 scripts/top3.py QUESTIONS.tsv --store DIR` prints only
the fraction whose expected session appears among the first three.

### Measure local search on macOS or Linux

From a checkout with the dependencies installed, run
`PYTHONPATH=src python3 scripts/benchmark.py --store DIR` on a converted
store. It builds a separate temporary index and removes it on exit.
Allow room for a second index. It prints aggregate timings for a fixed
two-word OpenCode search, including whole CLI calls, plus the number
of sessions returned. Zero matches measures a miss. Compare machines
using equivalent stores and the same Python and SQLite versions.
The benchmark does not run converters or sync any files.

## Explore forks and assemble a reading view

```sh
wadachi tree SID
wadachi find parser --family SID
wadachi fork SID --at 3
wadachi frankenstein SID:1-2 OTHER_SID:4 --text
```

Replace the IDs with unique session prefixes. The tree lists visible
sessions connected by fork, resume, continuation or subagent links in
either direction. Inferred links are marked. Run `dump --harness opencode`
to refresh older records. The OpenCode converter can infer forks from a
unique earlier title in the project and matching first user text.
Missing or ambiguous links leave histories separate.

The last two commands print labelled, constructed JSON. A fork selects
turns 1 through the cut. Frankenstein selects turns in the order given.
Both keep source session, turn and event references. Add `--text` for
masked prompts, steers and final replies. Calls, results and intermediate
narration are omitted. Missing or truncated dialogue, interrupted turns,
hidden conversation events and repeated source turns stop the preview.
A closing assistant message alone cannot prove a live session has finished. Check for conflicting instructions before
reusing excerpts. These commands never start agents, import sessions,
execute selected text, or restore files.

## Status

Version 0.1, a draft. The format, schemas, tools and conformance suite are
consistent with each other and tested. Antigravity, Claude Code, Codex,
Grok, OpenCode and web chat converters are available. The notes in `adapters/` say for each harness what has been checked
against real files and what has not.

### Follow an active session

Use `wadachi follow --list` for the ten most recently modified native session IDs.
Run `wadachi follow SESSION --harness codex --tail 5` on the host running
the agent. Use a full native or Wadachi ID. Claude Code (`claude-code`),
Codex and OpenCode are supported. Another agent can read JSON lines from
stdout. Match updates by event ID. Add `--text` only in a trusted environment.
Excerpts are masked and limited to 500 characters. They may still be sensitive.
Use the same annotation store as search. New events may have no annotations yet.

By default follow starts at the current end, checks every second and stops
on Ctrl-C. Use `--once --tail 5` for one sample. Visibility depends on when
the harness persists data. Changed sessions are remapped on each change.
Follow writes neither the archive nor the index. Run `wadachi dump` to
archive changes. Search updates its index when converted records change.

### Compare activity across hosts

`wadachi activity --since 24h --peer mac --json` compares timestamped events
in each host's store using the same inclusive start and exclusive end.
Peers require Rex and a matching Wadachi on PATH. Only aggregate counts
are returned. Replies count assistant text events. Hosts may share sessions,
so do not sum them as unique sessions. An unavailable or partial report
returns exit status 1. Omit the peer for local use. Add `--refresh` to run
the three native dumps first on each host. This may require substantial
temporary space for a database backup.
