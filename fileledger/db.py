"""SQLite catalog and schema."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

SCHEMA = r"""
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    hostname TEXT,
    platform TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS volumes (
    id INTEGER PRIMARY KEY,
    volume_key TEXT NOT NULL UNIQUE,
    label TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS mounts (
    id INTEGER PRIMARY KEY,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    volume_id INTEGER NOT NULL REFERENCES volumes(id) ON DELETE CASCADE,
    root_path TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(device_id, volume_id, root_path)
);

CREATE TABLE IF NOT EXISTS contents (
    id INTEGER PRIMARY KEY,
    hash_algorithm TEXT NOT NULL,
    digest BLOB NOT NULL,
    size INTEGER NOT NULL,
    mime_type TEXT,
    extension TEXT,
    first_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(hash_algorithm, digest)
);

CREATE INDEX IF NOT EXISTS idx_contents_size ON contents(size);
CREATE INDEX IF NOT EXISTS idx_contents_digest ON contents(hash_algorithm, digest);

CREATE TABLE IF NOT EXISTS scan_runs (
    id INTEGER PRIMARY KEY,
    mount_id INTEGER NOT NULL REFERENCES mounts(id) ON DELETE CASCADE,
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    files_seen INTEGER NOT NULL DEFAULT 0,
    bytes_seen INTEGER NOT NULL DEFAULT 0,
    files_hashed INTEGER NOT NULL DEFAULT 0,
    files_reused INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS locations (
    id INTEGER PRIMARY KEY,
    content_id INTEGER NOT NULL REFERENCES contents(id) ON DELETE CASCADE,
    mount_id INTEGER NOT NULL REFERENCES mounts(id) ON DELETE CASCADE,
    relative_path TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    inode INTEGER,
    status TEXT NOT NULL DEFAULT 'present' CHECK(status IN ('present', 'missing')),
    last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_scan_id INTEGER REFERENCES scan_runs(id),
    UNIQUE(mount_id, relative_path)
);

CREATE INDEX IF NOT EXISTS idx_locations_content ON locations(content_id);
CREATE INDEX IF NOT EXISTS idx_locations_mount_status ON locations(mount_id, status);
CREATE INDEX IF NOT EXISTS idx_locations_scan ON locations(last_scan_id);

CREATE TABLE IF NOT EXISTS classifications (
    id INTEGER PRIMARY KEY,
    content_id INTEGER NOT NULL REFERENCES contents(id) ON DELETE CASCADE,
    taxonomy_fingerprint TEXT NOT NULL,
    taxonomy_name TEXT NOT NULL,
    category TEXT,
    confidence REAL,
    action TEXT NOT NULL,
    backend TEXT NOT NULL,
    model TEXT,
    details_json TEXT,
    classified_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(content_id, taxonomy_fingerprint)
);

CREATE INDEX IF NOT EXISTS idx_classifications_category ON classifications(category);
"""


@dataclass(frozen=True, slots=True)
class ScanSummary:
    scan_id: int
    files_seen: int
    bytes_seen: int
    files_hashed: int
    files_reused: int
    errors: int


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA synchronous = NORMAL")
        self.conn.execute("PRAGMA busy_timeout = 30000")
        self.initialize()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        try:
            self.conn.execute("BEGIN")
            yield self.conn
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def initialize(self) -> None:
        self.conn.executescript(SCHEMA)
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(SCHEMA_VERSION),),
        )
        self.conn.commit()

    def ensure_device(self, name: str, *, hostname: str | None = None, platform: str | None = None) -> int:
        self.conn.execute(
            "INSERT INTO devices(name, hostname, platform) VALUES(?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET hostname=excluded.hostname, platform=excluded.platform, "
            "last_seen_at=CURRENT_TIMESTAMP",
            (name, hostname, platform),
        )
        row = self.conn.execute("SELECT id FROM devices WHERE name=?", (name,)).fetchone()
        assert row is not None
        self.conn.commit()
        return int(row["id"])

    def ensure_volume(self, volume_key: str, *, label: str | None = None) -> int:
        self.conn.execute(
            "INSERT INTO volumes(volume_key, label) VALUES(?, ?) "
            "ON CONFLICT(volume_key) DO UPDATE SET label=COALESCE(excluded.label, volumes.label), "
            "last_seen_at=CURRENT_TIMESTAMP",
            (volume_key, label),
        )
        row = self.conn.execute("SELECT id FROM volumes WHERE volume_key=?", (volume_key,)).fetchone()
        assert row is not None
        self.conn.commit()
        return int(row["id"])

    def ensure_mount(self, device_id: int, volume_id: int, root_path: str) -> int:
        self.conn.execute(
            "INSERT INTO mounts(device_id, volume_id, root_path) VALUES(?, ?, ?) "
            "ON CONFLICT(device_id, volume_id, root_path) DO UPDATE SET last_seen_at=CURRENT_TIMESTAMP",
            (device_id, volume_id, root_path),
        )
        row = self.conn.execute(
            "SELECT id FROM mounts WHERE device_id=? AND volume_id=? AND root_path=?",
            (device_id, volume_id, root_path),
        ).fetchone()
        assert row is not None
        self.conn.commit()
        return int(row["id"])

    def start_scan(self, mount_id: int) -> int:
        cur = self.conn.execute("INSERT INTO scan_runs(mount_id) VALUES(?)", (mount_id,))
        self.conn.commit()
        return int(cur.lastrowid)

    def finish_scan(self, summary: ScanSummary, *, status: str = "complete") -> None:
        self.conn.execute(
            "UPDATE scan_runs SET completed_at=CURRENT_TIMESTAMP, status=?, files_seen=?, bytes_seen=?, "
            "files_hashed=?, files_reused=?, errors=? WHERE id=?",
            (
                status,
                summary.files_seen,
                summary.bytes_seen,
                summary.files_hashed,
                summary.files_reused,
                summary.errors,
                summary.scan_id,
            ),
        )
        self.conn.commit()

    def cached_location(self, mount_id: int, relative_path: str, *, size: int, mtime_ns: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT l.content_id, c.hash_algorithm, c.digest FROM locations l "
            "JOIN contents c ON c.id=l.content_id "
            "WHERE l.mount_id=? AND l.relative_path=? AND l.size=? AND l.mtime_ns=? AND l.status='present'",
            (mount_id, relative_path, size, mtime_ns),
        ).fetchone()

    def upsert_content(
        self,
        *,
        hash_algorithm: str,
        digest: bytes,
        size: int,
        mime_type: str | None,
        extension: str | None,
    ) -> int:
        self.conn.execute(
            "INSERT INTO contents(hash_algorithm, digest, size, mime_type, extension) VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(hash_algorithm, digest) DO UPDATE SET last_seen_at=CURRENT_TIMESTAMP, "
            "mime_type=COALESCE(contents.mime_type, excluded.mime_type), "
            "extension=COALESCE(contents.extension, excluded.extension)",
            (hash_algorithm, digest, size, mime_type, extension),
        )
        row = self.conn.execute(
            "SELECT id FROM contents WHERE hash_algorithm=? AND digest=?", (hash_algorithm, digest)
        ).fetchone()
        assert row is not None
        return int(row["id"])

    def upsert_location(
        self,
        *,
        content_id: int,
        mount_id: int,
        relative_path: str,
        size: int,
        mtime_ns: int,
        inode: int | None,
        scan_id: int | None,
    ) -> None:
        self.conn.execute(
            "INSERT INTO locations(content_id, mount_id, relative_path, size, mtime_ns, inode, last_scan_id) "
            "VALUES(?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(mount_id, relative_path) DO UPDATE SET "
            "content_id=excluded.content_id, size=excluded.size, mtime_ns=excluded.mtime_ns, inode=excluded.inode, "
            "status='present', last_seen_at=CURRENT_TIMESTAMP, last_scan_id=excluded.last_scan_id",
            (content_id, mount_id, relative_path, size, mtime_ns, inode, scan_id),
        )

    def mark_unseen_missing(self, mount_id: int, scan_id: int) -> int:
        cur = self.conn.execute(
            "UPDATE locations SET status='missing' WHERE mount_id=? AND status='present' "
            "AND (last_scan_id IS NULL OR last_scan_id<>?)",
            (mount_id, scan_id),
        )
        self.conn.commit()
        return int(cur.rowcount)

    def duplicate_groups(self, *, min_size: int = 1, limit: int = 100) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT c.id AS content_id, c.hash_algorithm, hex(c.digest) AS digest_hex, c.size, "
                "COUNT(l.id) AS copies, c.size * (COUNT(l.id)-1) AS reclaimable_bytes "
                "FROM contents c JOIN locations l ON l.content_id=c.id AND l.status='present' "
                "WHERE c.size>=? GROUP BY c.id HAVING COUNT(l.id)>1 "
                "ORDER BY reclaimable_bytes DESC, copies DESC LIMIT ?",
                (min_size, limit),
            )
        )

    def locations_for_content(self, content_id: int) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT d.name AS device, v.volume_key, m.root_path, l.relative_path, l.status, l.inode "
                "FROM locations l JOIN mounts m ON m.id=l.mount_id "
                "JOIN devices d ON d.id=m.device_id JOIN volumes v ON v.id=m.volume_id "
                "WHERE l.content_id=? ORDER BY d.name, v.volume_key, l.relative_path",
                (content_id,),
            )
        )

    def stats(self) -> dict[str, int]:
        queries = {
            "unique_contents": "SELECT COUNT(*) FROM contents",
            "present_locations": "SELECT COUNT(*) FROM locations WHERE status='present'",
            "missing_locations": "SELECT COUNT(*) FROM locations WHERE status='missing'",
            "devices": "SELECT COUNT(*) FROM devices",
            "volumes": "SELECT COUNT(*) FROM volumes",
            "classified_contents": "SELECT COUNT(DISTINCT content_id) FROM classifications",
        }
        out = {key: int(self.conn.execute(sql).fetchone()[0]) for key, sql in queries.items()}
        out["duplicate_locations"] = int(
            self.conn.execute(
                "SELECT COALESCE(SUM(copies-1),0) FROM ("
                "SELECT COUNT(*) AS copies FROM locations WHERE status='present' GROUP BY content_id HAVING COUNT(*)>1)"
            ).fetchone()[0]
        )
        return out

    def record_classification(
        self,
        *,
        content_id: int,
        taxonomy_fingerprint: str,
        taxonomy_name: str,
        category: str | None,
        confidence: float | None,
        action: str,
        backend: str,
        model: str | None,
        details: dict[str, Any] | None = None,
        commit: bool = True,
    ) -> None:
        self.conn.execute(
            "INSERT INTO classifications(content_id, taxonomy_fingerprint, taxonomy_name, category, confidence, "
            "action, backend, model, details_json) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(content_id, taxonomy_fingerprint) DO UPDATE SET category=excluded.category, "
            "confidence=excluded.confidence, action=excluded.action, backend=excluded.backend, model=excluded.model, "
            "details_json=excluded.details_json, classified_at=CURRENT_TIMESTAMP",
            (
                content_id,
                taxonomy_fingerprint,
                taxonomy_name,
                category,
                confidence,
                action,
                backend,
                model,
                json.dumps(details, ensure_ascii=False, sort_keys=True) if details is not None else None,
            ),
        )
        if commit:
            self.conn.commit()

    def classification_for(self, content_id: int, taxonomy_fingerprint: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM classifications WHERE content_id=? AND taxonomy_fingerprint=?",
            (content_id, taxonomy_fingerprint),
        ).fetchone()

    def classification_candidates(self, taxonomy_fingerprint: str, *, limit: int = 1000) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT DISTINCT c.id AS content_id, c.hash_algorithm, hex(c.digest) AS digest_hex, c.size, "
                "c.mime_type, c.extension "
                "FROM contents c JOIN locations l ON l.content_id=c.id AND l.status='present' "
                "WHERE NOT EXISTS (SELECT 1 FROM classifications x WHERE x.content_id=c.id AND x.taxonomy_fingerprint=?) "
                "ORDER BY c.id LIMIT ?",
                (taxonomy_fingerprint, limit),
            )
        )

    def accessible_paths_for_content(self, content_id: int) -> list[Path]:
        rows = self.conn.execute(
            "SELECT m.root_path, l.relative_path FROM locations l JOIN mounts m ON m.id=l.mount_id "
            "WHERE l.content_id=? AND l.status='present' ORDER BY l.id",
            (content_id,),
        )
        return [Path(row["root_path"]) / row["relative_path"] for row in rows]

    def show_content(self, digest_prefix: str) -> list[sqlite3.Row]:
        prefix = digest_prefix.upper()
        return list(
            self.conn.execute(
                "SELECT c.id, c.hash_algorithm, hex(c.digest) AS digest_hex, c.size, c.mime_type, c.extension, "
                "x.category, x.confidence, x.action, x.taxonomy_name, x.classified_at "
                "FROM contents c LEFT JOIN classifications x ON x.content_id=c.id "
                "WHERE hex(c.digest) LIKE ? ORDER BY c.id, x.classified_at DESC",
                (prefix + "%",),
            )
        )
