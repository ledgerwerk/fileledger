"""FileLedger CLI."""

from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from . import __version__
from .bundles import export_bundle, import_bundle
from .classifier import classify_unknown
from .db import Database
from .scanner import ScanOptions, default_device_name, scan_path
from .taxonomy import load_taxonomy

app = typer.Typer(no_args_is_help=True, help="Content-addressed file catalog and cross-PC duplicate finder.")
console = Console()


def _version_callback(value: bool) -> None:
    if value:
        console.print(__version__)
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(False, "--version", callback=_version_callback, is_eager=True, help="Show version."),
) -> None:
    pass


@app.command("init")
def init_db(
    db_path: Path = typer.Option(Path("fileledger.sqlite3"), "--db", help="SQLite catalog path."),
) -> None:
    """Create or upgrade the SQLite catalog."""
    with Database(db_path) as db:
        console.print(f"Initialized {db.path}")


@app.command()
def scan(
    path: Path = typer.Argument(..., exists=True, file_okay=False, resolve_path=True),
    db_path: Path = typer.Option(Path("fileledger.sqlite3"), "--db"),
    device: str = typer.Option(default_device_name(), "--device", help="Stable logical computer name."),
    volume: str | None = typer.Option(None, "--volume", help="Stable volume key; use the same key when a drive moves PCs."),
    volume_label: str | None = typer.Option(None, "--volume-label"),
    hash_algorithm: str = typer.Option("blake3", "--hash", help="blake3 or sha256"),
    rehash: bool = typer.Option(False, "--rehash", help="Ignore size/mtime cache and hash every file."),
    mark_missing: bool = typer.Option(False, "--mark-missing", help="Mark unseen files missing after an error-free scan."),
    exclude: list[str] | None = typer.Option(None, "--exclude", help="Glob to exclude; repeatable."),
) -> None:
    """Scan a directory and store content hashes plus locations."""
    patterns = tuple(exclude) if exclude else ScanOptions().exclude
    opts = ScanOptions(hash_algorithm=hash_algorithm, rehash=rehash, exclude=patterns, mark_missing=mark_missing)
    with Database(db_path) as db:
        summary = scan_path(
            db,
            path,
            device_name=device,
            volume_key=volume,
            volume_label=volume_label,
            options=opts,
        )
    console.print(
        f"scan={summary.scan_id} files={summary.files_seen:,} hashed={summary.files_hashed:,} "
        f"reused={summary.files_reused:,} errors={summary.errors:,} bytes={summary.bytes_seen:,}"
    )


@app.command()
def stats(db_path: Path = typer.Option(Path("fileledger.sqlite3"), "--db"), json_output: bool = typer.Option(False, "--json")) -> None:
    """Show catalog counts."""
    with Database(db_path) as db:
        values = db.stats()
    if json_output:
        console.print_json(json.dumps(values))
        return
    table = Table(title="FileLedger catalog")
    table.add_column("Metric")
    table.add_column("Count", justify="right")
    for key, value in values.items():
        table.add_row(key.replace("_", " "), f"{value:,}")
    console.print(table)


@app.command()
def duplicates(
    db_path: Path = typer.Option(Path("fileledger.sqlite3"), "--db"),
    min_size: int = typer.Option(1, "--min-size", help="Minimum file size in bytes."),
    limit: int = typer.Option(100, "--limit"),
    show_locations: bool = typer.Option(False, "--locations"),
) -> None:
    """List exact duplicate content across all imported/scanned PCs."""
    with Database(db_path) as db:
        groups = db.duplicate_groups(min_size=min_size, limit=limit)
        table = Table(title="Exact duplicates")
        table.add_column("Hash")
        table.add_column("Size", justify="right")
        table.add_column("Copies", justify="right")
        table.add_column("Potential reclaim", justify="right")
        for row in groups:
            table.add_row(
                f"{row['digest_hex'][:16]}…",
                f"{int(row['size']):,}",
                str(row["copies"]),
                f"{int(row['reclaimable_bytes']):,}",
            )
        console.print(table)
        if show_locations:
            for row in groups:
                console.print(f"\n[bold]{row['digest_hex']}[/bold]")
                for loc in db.locations_for_content(int(row["content_id"])):
                    console.print(
                        f"  {loc['device']} :: {loc['volume_key']} :: {Path(loc['root_path']) / loc['relative_path']}"
                    )


@app.command("export")
def export_cmd(
    output: Path = typer.Argument(...),
    db_path: Path = typer.Option(Path("fileledger.sqlite3"), "--db"),
    device: str | None = typer.Option(None, "--device"),
) -> None:
    """Export present file identities/locations to a portable JSONL bundle."""
    with Database(db_path) as db:
        file_count, class_count = export_bundle(db, output, device=device)
    console.print(f"Exported {file_count:,} file records and {class_count:,} classifications to {output}")


@app.command("import")
def import_cmd(
    bundle: Path = typer.Argument(..., exists=True, dir_okay=False),
    db_path: Path = typer.Option(Path("fileledger.sqlite3"), "--db"),
) -> None:
    """Import a scan bundle from another PC into this catalog."""
    with Database(db_path) as db:
        file_count, class_count = import_bundle(db, bundle)
    console.print(f"Imported {file_count:,} file records and {class_count:,} classifications from {bundle}")


@app.command()
def classify(
    taxonomy: Path = typer.Argument(..., exists=True, dir_okay=False),
    db_path: Path = typer.Option(Path("fileledger.sqlite3"), "--db"),
    limit: int = typer.Option(100, "--limit"),
    model: str | None = typer.Option(None, "--model"),
    max_chars: int = typer.Option(40_000, "--max-chars"),
) -> None:
    """Classify previously unseen unique content with PyJev; identical hashes reuse the result."""
    tax = load_taxonomy(taxonomy)
    with Database(db_path) as db:
        result = classify_unknown(db, tax, limit=limit, model=model, max_chars=max_chars)
    console.print_json(json.dumps({"taxonomy": tax.name, "fingerprint": tax.fingerprint, **result}))


@app.command()
def show(
    hash_prefix: str = typer.Argument(..., help="Leading hex characters of a content hash."),
    db_path: Path = typer.Option(Path("fileledger.sqlite3"), "--db"),
) -> None:
    """Show one content identity and every known location."""
    with Database(db_path) as db:
        rows = db.show_content(hash_prefix)
        if not rows:
            raise typer.BadParameter("no content hash matches that prefix")
        content_id = int(rows[0]["id"])
        console.print_json(json.dumps([dict(row) for row in rows], default=str))
        for loc in db.locations_for_content(content_id):
            console.print(f"{loc['device']} :: {loc['volume_key']} :: {Path(loc['root_path']) / loc['relative_path']}")


@app.command("taxonomy-example")
def taxonomy_example() -> None:
    """Print a starter classification taxonomy."""
    console.print(Path(__file__).with_name("taxonomy.example.toml").read_text(encoding="utf-8"), markup=False)
