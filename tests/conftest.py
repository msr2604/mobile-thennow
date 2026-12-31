"""Small apps written into a temporary folder, so each test reads real files."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from journey_core.llm import Request

from thennow.gitio import FileChange

Write = Callable[[dict[str, str]], Path]


@pytest.fixture
def app(tmp_path: Path) -> Write:
    """Write `{path: text}` under a fresh folder and return the folder."""

    def write(files: dict[str, str]) -> Path:
        for rel, text in files.items():
            path = tmp_path / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return tmp_path

    return write


def change(root: Path, rel: str, needle: str) -> FileChange:
    """A one-line edit of `rel` on the first line that holds `needle`."""
    lines = (root / rel).read_text(encoding="utf-8").split("\n")
    number = next(n for n, line in enumerate(lines, 1) if needle in line)
    return FileChange(rel, "M", [number], [lines[number - 1] + " // old"], [lines[number - 1]])


YES = {"shows": "the goal", "evidence": "its title", "is_goal": "yes"}


def judged(answer: Callable[[Request], dict[str, Any] | Exception],
           verdict: dict[str, Any] | Exception = YES) -> Callable[
               [Request], dict[str, Any] | Exception]:
    """A model's answers, with `verdict` for the second look at a "done" (arrival.py)."""
    return lambda r: verdict if "is_goal" in r.schema["properties"] else answer(r)
