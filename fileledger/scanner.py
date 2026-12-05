"""Filesystem scanning with metadata cache and content-addressed identity."""

from __future__ import annotations

import fnmatch
import mimetypes
import os
import platform
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .db import Database, ScanSummary
from .hashing import hash_file


@dataclass(frozen=True, slots=True)
class ScanOptions:
    hash_algorithm: str = "blake3"
    rehash: bool = False
    follow_symlinks: bool = False
    exclude: tuple[str, ...] = (".git/*", "__pycache__/*", "*.tmp", "*.part")
    mark_missing: bool = False


def default_device_name() -> str:
    return socket.gethostname() or platform.node() or "unknown-device"


def default_volume_key(device_name: str, root: Path) -> str:
    import hashlib

    token = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:16]
    return f"local:{device_name}:{token}"


def _excluded(relative_path: str, patterns: tuple[str, ...]) -> bool:
    normalized = relative_path.replace(os.sep, "/")
    return any(fnmatch.fnmatch(normalized, pattern) for pattern in patterns)


def scan_path(
    db: Database,
    root: str | Path,
    *,
    device_name: str | None = None,
    volume_key: str | None = None,
    volume_label: str | None = None,
    options: ScanOptions | None = None,
    on_file: Callable[[Path, bool], None] | None = None,
) -> ScanSummary:
    options = options or ScanOptions()
    root_path = Path(root).expanduser().resolve()
    if not root_path.is_dir():
        raise ValueError(f"scan root is not a directory: {root_path}")

    device_name = device_name or default_device_name()
    volume_key = volume_key or default_volume_key(device_name, root_path)
    device_id = db.ensure_device(device_name, hostname=socket.gethostname(), platform=platform.platform())
    volume_id = db.ensure_volume(volume_key, label=volume_label)
    mount_id = db.ensure_mount(device_id, volume_id, str(root_path))
    scan_id = db.start_scan(mount_id)

    files_seen = bytes_seen = files_hashed = files_reused = errors = 0
    inode_cache: dict[tuple[int, int, int], tuple[int, bytes]] = {}

    try:
        for dirpath, dirnames, filenames in os.walk(root_path, followlinks=options.follow_symlinks):
            current = Path(dirpath)
            rel_dir = current.relative_to(root_path)
            dirnames[:] = [
                name
                for name in dirnames
                if not _excluded(str((rel_dir / name) if rel_dir != Path(".") else Path(name)) + "/", options.exclude)
            ]
            for filename in filenames:
                path = current / filename
                rel = path.relative_to(root_path).as_posix()
                if _excluded(rel, options.exclude):
                    continue
                try:
                    stat = path.stat(follow_symlinks=options.follow_symlinks)
                    if not path.is_file():
                        continue
                    size = int(stat.st_size)
                    mtime_ns = int(stat.st_mtime_ns)
                    inode = int(stat.st_ino) if getattr(stat, "st_ino", 0) else None
                    files_seen += 1
                    bytes_seen += size

                    cached = None if options.rehash else db.cached_location(
                        mount_id, rel, size=size, mtime_ns=mtime_ns
                    )
                    if cached is not None:
                        content_id = int(cached["content_id"])
                        reused = True
                        files_reused += 1
                    else:
                        inode_key = (inode or -1, size, mtime_ns)
                        inode_hit = inode_cache.get(inode_key) if inode is not None and not options.rehash else None
                        if inode_hit is not None:
                            content_id, _digest = inode_hit
                            reused = True
                            files_reused += 1
                        else:
                            digest = hash_file(path, options.hash_algorithm)
                            mime_type, _ = mimetypes.guess_type(path.name)
                            content_id = db.upsert_content(
                                hash_algorithm=options.hash_algorithm,
                                digest=digest,
                                size=size,
                                mime_type=mime_type,
                                extension=path.suffix.lower() or None,
                            )
                            if inode is not None:
                                inode_cache[inode_key] = (content_id, digest)
                            reused = False
                            files_hashed += 1

                    db.upsert_location(
                        content_id=content_id,
                        mount_id=mount_id,
                        relative_path=rel,
                        size=size,
                        mtime_ns=mtime_ns,
                        inode=inode,
                        scan_id=scan_id,
                    )
                    if files_seen % 500 == 0:
                        db.conn.commit()
                    if on_file is not None:
                        on_file(path, reused)
                except (OSError, PermissionError):
                    errors += 1
                    continue
        db.conn.commit()
        summary = ScanSummary(scan_id, files_seen, bytes_seen, files_hashed, files_reused, errors)
        if options.mark_missing and errors == 0:
            db.mark_unseen_missing(mount_id, scan_id)
        db.finish_scan(summary, status="complete" if errors == 0 else "complete_with_errors")
        return summary
    except BaseException:
        summary = ScanSummary(scan_id, files_seen, bytes_seen, files_hashed, files_reused, errors + 1)
        db.finish_scan(summary, status="failed")
        raise
