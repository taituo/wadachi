# Continuing a session elsewhere

```sh
wadachi resume SESSION --to TARGET [--cwd DIR] [--turns N] [--tool-chars N] [--model NAME] [--into ID]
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
| `agy` | a conversation database in agy's `conversations/` | 1.6.4: continued with a real model, UI seen |
| `pi` | a session file in `PI_CODING_AGENT_DIR/sessions/`, as Pi documents it | 1.2.0 and 1.12.0: request compared |
| `pi-durable` | a new SQLite storage file, through Pi Durable's own API; its path is printed | 1.12.0: request compared |
| `pi-roam` | into a session Pi Roam has made, through Pi Durable's own API | 1.12.0: request compared, UI seen |
| `text` | nothing; the conversation goes to standard output | |

"Request compared": the CLI resumed the session against a local stand-in for
the model's API, and every message, call and result of the view was in the
request it sent, in order.

**Anything else**, Kiro included, takes `text`: give it as the first message, or
have the agent run the command and read the output. No Kiro session file has
been measured yet ([`adapters/kiro-cli.md`](../adapters/kiro-cli.md)).

### Antigravity

agy's steps are protocol buffers without a published schema. What is written
was read from conversations agy 1.6.4 made itself: user input is step type 14
(text in field 19.2 and 19.3.1), a model's answer 15 (20.1 and 20.8, a tool
call in 20.7), a tool's result 132 (140.2.1). Before writing, the schema of the
newest conversation on the machine is compared with the known one; only its
table definitions are read. When it differs, agy is asked to read a private
text file in the store's `handoff/` instead.

### Pi Durable and Pi Roam

Both need `node` and an installed `@earendil-works/pi-durable`, found in
`--cwd` or among npm's global packages (Pi Roam brings its own). The npm
package named plain `pi-durable` is something else.

- **Pi Durable** is a library. Open the printed file with
  `openNodeSqliteStorage(file)`; `harness.root()` is the conversation.
- **Pi Roam** makes its sessions itself. Make one there with any first message,
  stop the Pi, and name the session: the last id in its address, or the path of
  its `store.sqlite` for a Pi started with `--dir`.

  ```sh
  pi-roam stop
  wadachi resume SESSION --to pi-roam --into 01a2bc5a-...
  pi-roam start
  ```

  A running session is refused. This writes into a session that exists, all in
  one commit. Messages the record says a person wrote are shown as written by
  the one person who has written in that session. With several people there,
  they stay without an author, which Pi Roam shows as "Agent".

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

Every run makes a new session and overwrites nothing. `pi-roam` is the
exception: it adds to the session you name.

## Limits

- Images and attachments do not come along. The note names the files.
- The model sees calls to tools its new harness may not have.
- Dumping the new session into the store stores the old conversation a second
  time, inside it. The note's session id tells which one it came from.
- Grok, OpenCode and Pi need a model they know. It is taken from their settings or
  last use; `--model` overrides it.

## Installing the skill

```sh
for d in ~/.claude/skills ~/.agents/skills ~/.gemini/skills; do mkdir -p "$d"; cp -r skills/wadachi-resume "$d/"; done
```
