"""Harness converters. Add each finished adapter to REGISTRY."""

from .base import Converter
from . import antigravity, claude_code, codex, grok, opencode, web_chat

REGISTRY: dict[str, Converter] = {"antigravity": antigravity, "claude-code": claude_code, "codex": codex, "grok": grok, "opencode": opencode,
                                  "web-chat": web_chat}
