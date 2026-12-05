from pathlib import Path

from fileledger.db import Database
from fileledger.scanner import ScanOptions, scan_path


def test_classification_attaches_to_content_not_path(tmp_path: Path) -> None:
    root = tmp_path / "files"
    root.mkdir()
    (root / "one.txt").write_text("invoice 123", encoding="utf-8")
    (root / "two.txt").write_text("invoice 123", encoding="utf-8")

    with Database(tmp_path / "catalog.sqlite3") as db:
        scan_path(db, root, device_name="pc", volume_key="vol", options=ScanOptions(hash_algorithm="sha256"))
        group = db.duplicate_groups()[0]
        content_id = int(group["content_id"])
        db.record_classification(
            content_id=content_id,
            taxonomy_fingerprint="tax-v1",
            taxonomy_name="test",
            category="finance.invoice",
            confidence=0.99,
            action="selected",
            backend="test",
            model=None,
            details={"ok": True},
        )
        row = db.classification_for(content_id, "tax-v1")
        assert row is not None
        assert row["category"] == "finance.invoice"
        assert len(db.locations_for_content(content_id)) == 2
