# Continuing a session elsewhere

```sh
wadachi resume SESSION --to TARGET [--cwd DIR] [--turns N] [--tool-chars N] [--model NAME]
```

`SESSION` is a session id in the store or its beginning, a session file, or an
exported web chat (stored first, see [`adapters/web-chat.md`](../adapters/web-chat.md)).
The command that opens the new session goes to standard output, sizes and
counts to standard error. For agents there is a skill:
[`skills/wadachi-resume`](../skills/wadachi-resume/SKILL.md).

| Target | What is written | Checked |
|---|---|---|
| `claude-code` | a transcript in `CLAUDE_CONFIG_DIR/projects/` | 2.1.358: request compared, UI seen |
| `codex` | a rollout in `CODEX_HOME/sessions/` | 0.177.4: request compared, UI seen; 0.180.0: request compared |
| `opencode` | through `opencode import`, never its database directly | 1.19.6: request compared, UI seen |
| `grok` | `chat_history.jsonl` and `summary.json` in `GROK_HOME/sessions/` | 1.0.112: a constructed session of this form, request seen |
| `agy` | a private text file in the store's `handoff/`, which agy is asked to read | 1.6.4: a constructed file read and answered from |
| `text` | nothing; the conversation goes to standard output | |

"Request compared": the CLI resumed the session against a local stand-in for
the model's API, and every message, call and result of the view was in the
request it sent, in order. Antigravity keeps its conversations as protocol
buffers without a published schema, so it gets text and not a native session.

## What the new session holds

It is a view given to a model, not a record. The record stays as it is.

- First a note: where the conversation comes from, that the replies are
  another assistant's, what is missing, and where the full record is.
- Prompts, replies, and tool calls with their results, as real tool calls, so
  that tool output stays marked as tool output.
- The `secrets` layer is applied. A mask that cannot be applied stops the
  command. Events the `noise` layer marks are left out.
- A reply the export did not hold is labelled as such.
- Reasoning, the old harness's own context, usage and the like are left out
  and counted. Another harness has its own, and reasoning cannot be moved.
- Tool input and output over `--tool-chars` lose their middle, with the event
  id to find the whole. Prompts and replies are never cut.
- With `--turns N`, earlier turns become digest lines.
- A message without a time takes the one before it. This is in the view only.

Every run makes a new session and overwrites nothing.

## Limits

- Images and attachments do not come along. The note names the files.
- The model sees calls to tools its new harness may not have.
- Dumping the new session into the store stores the old conversation a second
  time, inside it. The note's session id tells which one it came from.
- Grok and OpenCode need a model they know. It is taken from their settings or
  last use; `--model` overrides it.

## Installing the skill

```sh
for d in ~/.claude/skills ~/.agents/skills; do mkdir -p "$d"; cp -r skills/wadachi-resume "$d/"; done
```
