# Web chat export prompts

Three prompts that ask a chat model to write its own conversation down as
`conversation.jsonl`. Paste one as the last message of the chat.

| Prompt | For |
|---|---|
| [Short](Wadachi-Short.txt) | everyday use |
| [Full](Wadachi-Full.txt) | long chats, tools and attachments |
| [Mini](Wadachi-Mini.txt) | small models, or typing on a phone |

All three give the same format. Save the answer in UTF-8, without Markdown
fences, and check it for private data before sharing it. Then:

```sh
wadachi convert web-chat conversation.jsonl --store DIR      # keep it
wadachi resume conversation.jsonl --to claude-code           # or go on from it
```

**Use a file export when the platform or a browser tool makes one.** A prompt is
the second choice: the model writes from what it still sees, and nothing can
check its copy against the original. In a measured Grok export 9 of 11 replies
were the model's own descriptions, unmarked, in a file that passed every
check. The prompts now ask for an empty record instead, which the converter
marks as missing. A model can still ignore that.
