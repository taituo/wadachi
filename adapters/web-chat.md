# Web chats

The converter is `src/wadachi/convert/web_chat.py`. It uses the shared base.
No conversation content appears in these notes or tests.

```sh
wadachi convert web-chat FILE... --store DIR     # .md, .jsonl or a zip of them
```

Exports have no fixed place, so `dump` finds none: name the file.

## Sources

| Fact | Status |
|---|---|
| Markdown export: front matter `title`, `source`, `created`, `exported`, `messages`; then `## You` or `## <assistant>`, a `<!-- time -->` comment with milliseconds, and the text; attachments in `attachments/` of the same zip | measured on one ChatGPT export, 2026-12-28 |
| That export holds no conversation id, no model and no tool calls, only the visible messages, including those written between tool calls | measured on the same export |
| JSONL snapshot: `{"role", "content"}` per line, written by the chat's own model on request | measured on one Grok export, 2026-12-28 |
| A model that no longer sees its early replies replaces them with descriptions in brackets. It did not mark them, and every checksum was right | measured on the same export: 9 of 11 replies |
| `export-report.json` beside a snapshot: `source_platform`, `source_completeness`, `known_missing_content` | measured on the same export |
| `source_time`, `uncertain`, `tool`, `call_id`, `args`, roles `tool_call` and `tool` | from the export prompt; constructed tests only |
| The platforms' own account exports (`conversations.json`) | not read yet: no real file seen |

## Mapping

- **Harness:** the platform with `-web`: `chatgpt-web`, `grok-web`. Plain
  `grok` is the Grok CLI. Without a named platform it is `web-chat`.
- **Session id of a Markdown export:** `created/<time>` as native id
  (`inferred:export-created-time`). A later export of the same chat, now
  longer, is therefore the same session, and annotations stay attached.
- **Session id of a snapshot:** `sha256/<hash>` (`inferred:snapshot-hash`).
  Two different captures never collide, wherever the files lie.
- **A reply that is not the original** has `text_truncated: true`. The rule is
  in `how`: `inferred:whole-text-in-brackets` when the whole reply is one line
  in brackets, `inferred:marked-uncertain` when the model said so. The source
  is then `truncated`, as it is when the report says `partial` or a record has
  `gap_before` or `gap_after`.
- **What the model still knew** of a lost message is in `raw.note`. `resume`
  shows it as the exporting model's note, never as the reply.
- **An answer as it came:** a JSON array is read like lines. Whatever is not a
  message, such as a code fence, a remark or a line cut short, is a `record`
  event with the text in `raw.unparsed`. A line that begins like a message and
  is not whole makes the source `truncated`. So does an `end` line whose
  `count` is not the number of messages, or whose `complete` is false.
- **Message count:** when the front matter's `messages` differs from the
  number found, conversion stops. A quoted export inside a message can cause
  that; nothing is guessed.
- `f1` is the conversation, `f2` is reserved, `f3` is `export-report.json`.
  A zip's members have the path `chat.zip/conversation.md`. Every other member
  is in `unread` with its hash.

## Limits

A valid file says nothing about whether a model copied the chat faithfully. A
paraphrase without brackets cannot be told from the original. Prefer an export
the platform makes over a snapshot the model writes.
