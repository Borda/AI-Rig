"""Build the throwaway project files the test-plan tests read."""

from pathlib import Path


def write_file(root: Path, relative: str, text: str) -> None:
    """Write one fixture file, creating parent directories."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
