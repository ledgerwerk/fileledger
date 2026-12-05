"""Streaming content hashing."""

from __future__ import annotations

import hashlib
from pathlib import Path

CHUNK_SIZE = 4 * 1024 * 1024


def hash_file(path: Path, algorithm: str = "blake3") -> bytes:
    """Return a binary content digest without loading the whole file into memory."""
    if algorithm == "blake3":
        try:
            from blake3 import blake3
        except ImportError as exc:  # pragma: no cover - package dependency normally supplies this
            raise RuntimeError("BLAKE3 support is not installed; install fileledger normally or use --hash sha256") from exc
        hasher = blake3()
    elif algorithm == "sha256":
        hasher = hashlib.sha256()
    else:
        raise ValueError(f"unsupported hash algorithm: {algorithm}")

    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK_SIZE):
            hasher.update(chunk)
    return hasher.digest()
