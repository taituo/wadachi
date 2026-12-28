"""The prompts to copy from prompts/README.md are the files beside it."""

import re
from pathlib import Path

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"


def test_readme_blocks_are_the_files():
    blocks = re.findall(r"^## (\w+)\n\n```text\n(.*?)^```$", (PROMPTS / "README.md").read_text(encoding="utf-8"), re.M | re.S)
    files = {p.stem.removeprefix("export-"): p.read_text(encoding="utf-8") for p in PROMPTS.glob("export-*.txt")}
    assert {name.lower(): text for name, text in blocks} == files
