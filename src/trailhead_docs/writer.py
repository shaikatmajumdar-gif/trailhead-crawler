"""Filesystem output: numbered folders, atomic writes."""

import os
import tempfile
from pathlib import Path

from trailhead_docs.urls import slugify


def folder_name(index: int, total: int, title: str) -> str:
    """``01-apex-basics`` - zero-padded so lexical order == logical order."""
    width = max(2, len(str(total)))
    return f"{index:0{width}d}-{slugify(title)}"


def write_atomic(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` via temp file + rename (never half-written)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
