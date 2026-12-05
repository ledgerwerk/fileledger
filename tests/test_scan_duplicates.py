from pathlib import Path

from fileledger.db import Database
from fileledger.scanner import ScanOptions, scan_path


def test_scan_finds_duplicates_and_reuses_unchanged_files(tmp_path: Path) -> None:
    root = tmp_path / "files"
    root.mkdir()
    (root / "a.txt").write_text("same", encoding="utf-8")
    (root / "b.txt").write_text("same", encoding="utf-8")
    (root / "c.txt").write_text("different", encoding="utf-8")

    with Database(tmp_path / "catalog.sqlite3") as db:
        first = scan_path(
            db,
            root,
            device_name="pc-a",
            volume_key="vol-a",
            options=ScanOptions(hash_algorithm="sha256"),
        )
        assert first.files_seen == 3
        assert first.files_hashed == 3
        groups = db.duplicate_groups()
        assert len(groups) == 1
        assert groups[0]["copies"] == 2

        second = scan_path(
            db,
            root,
            device_name="pc-a",
            volume_key="vol-a",
            options=ScanOptions(hash_algorithm="sha256"),
        )
        assert second.files_seen == 3
        assert second.files_hashed == 0
        assert second.files_reused == 3
