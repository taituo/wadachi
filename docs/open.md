# What is open in Rex

A harness's files say what happened in a session. They do not say where it ran,
and once the agent is closed nobody knows. `wadachi open` reads it from
[Rex](https://www.superlogical.com/rex) while it is still there.

```sh
wadachi open                         # the agents open now, with native session ids
wadachi open --at '2026-12-29 01:30' # those that were open then, local time
wadachi open --missing               # those that went away with Rex or the machine
wadachi open --reopen                # open them again, each in its own Rex session
wadachi dump --from-rex              # convert only the sessions that are open
```

## In the background

```sh
wadachi service install --dry-run    # show the files, change nothing
wadachi service install              # note what is open, once a minute
wadachi service install --dump 60    # and dump every session once an hour
wadachi service uninstall            # stop; what was written stays
```

A systemd user timer on Linux, a launchd agent on macOS. On Linux, timers run
without a login only after `loginctl enable-linger`. `dump` reads every source
file on each run, so with many sessions choose a long interval.

Sessions need no such care: the harnesses write their files whether or not this
runs, and the next `dump` finds them. Only the place of an agent that was opened
and closed between two notes is lost.

## The log

`~/.wadachi/open/log.jsonl`, or `$WADACHI_OPEN/log.jsonl`. It is an index beside
the store, not a session record, and never a `parent` link. A line is added when

- the set of open agents, or something recorded about one, changes,
- the Rex server is another run than before (`server.instance`), or
- Rex does not answer: `{"down": true}`. Looking never starts a server.

Each agent has its `harness`, native `session` id, `rex` session, window and
block, `cwd`, and the few flags needed to open it again. Prompts and other
arguments are never written. `known_by` says where the id came from: `program`
(the agent itself), `title` (Codex's terminal title, if one thread has that name)
or `command` (what it was started with, which it may have left since). An id
that cannot be read is `null`.

What the log proves is that a session was open in a block at a time. That two
sessions followed each other in one block, or shared a folder, is a hint that
they belong together and nothing more.

A plugin can tell the id itself, by writing `{"agent", "pid", "session"}` to
`~/.wadachi/open/blocks/BLOCK.json`, where BLOCK is `$REX_BLOCK` without `block:`.

## Checked

Linux with Rex 1.0.1. On macOS the argument parser and the launchd file are
tested, but the whole has not yet been run on a Mac.
