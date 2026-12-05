from pathlib import Path

from fileledger.bundles import export_bundle, import_bundle
from fileledger.db import Database
from fileledger.scanner import ScanOptions, scan_path


def _scan(db_path: Path, root: Path, device: str, volume: str) -> None:
    with Database(db_path) as db:
        scan_path(db, root, device_name=device, volume_key=volume, options=ScanOptions(hash_algorithm="sha256"))


def test_two_pc_bundles_find_cross_machine_duplicate(tmp_path: Path) -> None:
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "report.pdf").write_bytes(b"not really a pdf, but identical bytes")
    (b / "renamed.bin").write_bytes(b"not really a pdf, but identical bytes")

    db_a = tmp_path / "a.sqlite3"
    db_b = tmp_path / "b.sqlite3"
    _scan(db_a, a, "pc-a", "vol-a")
    _scan(db_b, b, "pc-b", "vol-b")

    bundle_a = tmp_path / "a.jsonl"
    bundle_b = tmp_path / "b.jsonl"
    with Database(db_a) as db:
        assert export_bundle(db, bundle_a) == (1, 0)
    with Database(db_b) as db:
        assert export_bundle(db, bundle_b) == (1, 0)

    with Database(tmp_path / "central.sqlite3") as central:
        assert import_bundle(central, bundle_a) == (1, 0)
        assert import_bundle(central, bundle_b) == (1, 0)
        groups = central.duplicate_groups()
        assert len(groups) == 1
        assert groups[0]["copies"] == 2
        assert len(central.locations_for_content(groups[0]["content_id"])) == 2


def test_bundle_transfers_classification_for_known_hash(tmp_path: Path) -> None:
    root = tmp_path / "source"
    root.mkdir()
    (root / "invoice.txt").write_text("invoice 123", encoding="utf-8")
    source_db_path = tmp_path / "source.sqlite3"
    bundle = tmp_path / "classified.jsonl"

    with Database(source_db_path) as source:
        scan_path(
            source,
            root,
            device_name="pc-a",
            volume_key="vol-a",
            options=ScanOptions(hash_algorithm="sha256"),
        )
        content_id = int(source.conn.execute("SELECT id FROM contents").fetchone()[0])
        source.record_classification(
            content_id=content_id,
            taxonomy_fingerprint="tax-v1",
            taxonomy_name="personal",
            category="finance.invoice",
            confidence=0.98,
            action="selected",
            backend="test",
            model=None,
            details={"source": "unit-test"},
        )
        assert export_bundle(source, bundle) == (1, 1)

    with Database(tmp_path / "central.sqlite3") as central:
        assert import_bundle(central, bundle) == (1, 1)
        content_id = int(central.conn.execute("SELECT id FROM contents").fetchone()[0])
        row = central.classification_for(content_id, "tax-v1")
        assert row is not None
        assert row["category"] == "finance.invoice"
        assert row["confidence"] == 0.98
