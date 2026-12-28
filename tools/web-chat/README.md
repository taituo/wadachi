# Web chat snapshots

Paste one of [Full](Wadachi-Full.txt), [Short](Wadachi-Short.txt) or
[Mini](Wadachi-Mini.txt) at the end of a conversation. Save the JSONL
without Markdown fences in UTF-8 with LF line endings and a final LF.
Review the capture for private data before sharing it.

Run from this directory with Python 3.10 or later. The first check uses
only the standard library. Install this repository's Python package for
conversion and session validation.

```sh
python wadachi_chat.py conversation.jsonl
python wadachi_chat.py conversation.jsonl --convert chat-001 --store store
python wadachi_chat.py store/sessions/s_EXAMPLE.jsonl --session
```

Replace the example session path with the path printed by conversion.
Use a fresh archive key for each capture. The archived source path
determines session identity. Existing files are never overwritten.
If conversion fails after saving the source, that key remains occupied.

This tool accepts model transcriptions only. Use a platform export when
you need an independent original. The header records model provenance
and unknown completeness. Validation checks structure and conversion
fidelity to the snapshot. It cannot verify the model's transcription.
Only parseable source_time strings on records without an uncertainty
flag can become event times. Estimates and capture times remain in raw.
