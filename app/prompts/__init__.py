"""Agent instructions live in Markdown files next to this one, so we can iterate on them
without touching code. load("clue_writer") returns the text of clue_writer.md."""

from functools import cache
from pathlib import Path


@cache
def load(name: str) -> str:
    return (Path(__file__).parent / f"{name}.md").read_text()
