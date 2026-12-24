from __future__ import annotations

from pathlib import Path


def resolve_directory(path: Path) -> Path:
    """Resolve a managed directory, failing on symlink loops in every Python version.

    Non-strict Path.resolve does not report every symlink loop: since Python 3.13 it reports
    none, and before that it misses a looping component followed by "..". Only strict
    resolution reports them (OSError ELOOP; RuntimeError before 3.13). A missing directory is
    legitimate before the first install, so it falls back to lexical resolution.
    """
    try:
        return path.resolve(strict=True)
    except FileNotFoundError:
        return path.resolve()
