"""The prompts to copy from prompts/README.md are the files beside it."""

from pathlib import Path

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"


def test_readme_blocks_are_the_files():
    blocks = {}
    for section in (PROMPTS / "README.md").read_text(encoding="utf-8").split("\n## ")[1:]:
        heading, _, body = section.partition("\n")
        _, found, rest = body.partition("```text\n")
        if found:
            blocks[heading.lower().replace(" ", "-")] = rest.partition("```")[0]
    files = {p.stem.removeprefix("export-"): p.read_text(encoding="utf-8") for p in PROMPTS.glob("export-*.txt")}
    assert blocks == files


def test_the_drop_page_has_the_default_prompt():
    package = PROMPTS.parent / "src/wadachi/export_prompt.txt"
    assert package.read_text(encoding="utf-8") == (PROMPTS / "export-once.txt").read_text(encoding="utf-8")
