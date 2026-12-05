"""Portable JSONL bundles for moving catalog facts between PCs."""

from __future__ import annotations

import json
from pathlib import Path

from .db import Database

BUNDLE_FORMAT = "fileledger.bundle.v1"


def export_bundle(db: Database, output: str | Path, *, device: str | None = None) -> tuple[int, int]:
    """Export present locations plus classifications for their content identities."""
    output_path = Path(output).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    params: list[object] = []
    where = "WHERE l.status='present'"
    if device:
        where += " AND d.name=?"
        params.append(device)

    location_rows = list(
        db.conn.execute(
            "SELECT d.name AS device, d.hostname, d.platform, v.volume_key, v.label AS volume_label, "
            "m.root_path, l.relative_path, l.size, l.mtime_ns, l.inode, c.hash_algorithm, "
            "hex(c.digest) AS digest_hex, c.mime_type, c.extension "
            "FROM locations l JOIN contents c ON c.id=l.content_id "
            "JOIN mounts m ON m.id=l.mount_id JOIN devices d ON d.id=m.device_id "
            "JOIN volumes v ON v.id=m.volume_id "
            f"{where} ORDER BY d.name, v.volume_key, m.root_path, l.relative_path",
            params,
        )
    )

    content_keys = {(str(row["hash_algorithm"]), str(row["digest_hex"])) for row in location_rows}
    classification_rows: list[dict[str, object]] = []
    for hash_algorithm, digest_hex in sorted(content_keys):
        rows = db.conn.execute(
            "SELECT c.hash_algorithm, hex(c.digest) AS digest_hex, x.taxonomy_fingerprint, x.taxonomy_name, "
            "x.category, x.confidence, x.action, x.backend, x.model, x.details_json, x.classified_at "
            "FROM classifications x JOIN contents c ON c.id=x.content_id "
            "WHERE c.hash_algorithm=? AND hex(c.digest)=?",
            (hash_algorithm, digest_hex),
        )
        classification_rows.extend(dict(row) for row in rows)

    with output_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"type": "header", "format": BUNDLE_FORMAT}, sort_keys=True) + "\n")
        for row in location_rows:
            fh.write(json.dumps({"type": "file", **dict(row)}, ensure_ascii=False, sort_keys=True) + "\n")
        for row in classification_rows:
            fh.write(json.dumps({"type": "classification", **row}, ensure_ascii=False, sort_keys=True) + "\n")
    return len(location_rows), len(classification_rows)


def import_bundle(db: Database, bundle: str | Path) -> tuple[int, int]:
    """Import locations and classifications; identical hashes naturally converge."""
    bundle_path = Path(bundle).expanduser().resolve()
    files = classifications = 0
    mount_cache: dict[tuple[str, str, str], int] = {}
    content_cache: dict[tuple[str, str], int] = {}

    with bundle_path.open("r", encoding="utf-8") as fh:
        header = json.loads(fh.readline())
        if header.get("type") != "header" or header.get("format") != BUNDLE_FORMAT:
            raise ValueError(f"unsupported bundle format: {header}")

        for line_no, line in enumerate(fh, start=2):
            if not line.strip():
                continue
            item = json.loads(line)
            record_type = item.get("type")

            if record_type == "file":
                device = str(item["device"])
                volume_key = str(item["volume_key"])
                root_path = str(item["root_path"])
                mount_key = (device, volume_key, root_path)
                mount_id = mount_cache.get(mount_key)
                if mount_id is None:
                    device_id = db.ensure_device(device, hostname=item.get("hostname"), platform=item.get("platform"))
                    volume_id = db.ensure_volume(volume_key, label=item.get("volume_label"))
                    mount_id = db.ensure_mount(device_id, volume_id, root_path)
                    mount_cache[mount_key] = mount_id

                hash_algorithm = str(item["hash_algorithm"])
                digest_hex = str(item["digest_hex"])
                digest = bytes.fromhex(digest_hex)
                content_id = db.upsert_content(
                    hash_algorithm=hash_algorithm,
                    digest=digest,
                    size=int(item["size"]),
                    mime_type=item.get("mime_type"),
                    extension=item.get("extension"),
                )
                content_cache[(hash_algorithm, digest_hex)] = content_id
                db.upsert_location(
                    content_id=content_id,
                    mount_id=mount_id,
                    relative_path=str(item["relative_path"]),
                    size=int(item["size"]),
                    mtime_ns=int(item["mtime_ns"]),
                    inode=int(item["inode"]) if item.get("inode") is not None else None,
                    scan_id=None,
                )
                files += 1

            elif record_type == "classification":
                hash_algorithm = str(item["hash_algorithm"])
                digest_hex = str(item["digest_hex"])
                content_id = content_cache.get((hash_algorithm, digest_hex))
                if content_id is None:
                    row = db.conn.execute(
                        "SELECT id FROM contents WHERE hash_algorithm=? AND hex(digest)=?",
                        (hash_algorithm, digest_hex),
                    ).fetchone()
                    if row is None:
                        raise ValueError(
                            f"classification at line {line_no} references unknown content {hash_algorithm}:{digest_hex}"
                        )
                    content_id = int(row["id"])
                details = json.loads(item["details_json"]) if item.get("details_json") else None
                db.record_classification(
                    content_id=content_id,
                    taxonomy_fingerprint=str(item["taxonomy_fingerprint"]),
                    taxonomy_name=str(item["taxonomy_name"]),
                    category=item.get("category"),
                    confidence=float(item["confidence"]) if item.get("confidence") is not None else None,
                    action=str(item["action"]),
                    backend=str(item["backend"]),
                    model=item.get("model"),
                    details=details,
                    commit=False,
                )
                classifications += 1
            else:
                raise ValueError(f"invalid bundle record at line {line_no}: {record_type!r}")

            if (files + classifications) % 1000 == 0:
                db.conn.commit()

    db.conn.commit()
    return files, classifications
