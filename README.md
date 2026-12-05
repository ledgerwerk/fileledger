# FileLedger MVP

A small, content-addressed file catalog for exact duplicate detection across multiple PCs. It scans all regular files, stores one row per unique content hash, tracks every location separately, and can optionally classify extractable documents with PyJev.

This MVP is deliberately **read-only with respect to your files**: it never deletes, moves, or renames them.

## Why this shape

- **One unique content record per hash.** If the same file appears on three PCs, classification is stored once against the content identity.
- **SQLite is the catalog.** Files themselves stay on disk; the database stores hashes, locations, metadata, classifications, and scan history.
- **No `src/` layer.** The import package is directly under `fileledger/`.
- **Dynamic versioning.** `setuptools-scm` derives the version from Git tags and writes `fileledger/_version.py` at build time.
- **Cross-PC without a server yet.** Each PC can scan locally, export a JSONL bundle, and a central catalog can import those bundles.
- **Safe first.** Duplicate output is advisory only. Backups and hard links can be intentional.

## Install for development

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
python -m pip install -e '.[dev]'
```

Optional PyJev/PDF classification:

```bash
python -m pip install -e '.[jev,dev]'
export TYPESAFE_API_KEY='...'
```

## Dynamic versioning

Start the repository and create the first version tag:

```bash
git init
git add .
git commit -m "Initial FileLedger MVP"
git tag v0.1.0
fileledger --version
```

Without Git metadata the configured fallback is `0.0.0`.

## One-PC quick start

```bash
fileledger init --db ~/fileledger/catalog.sqlite3
fileledger scan ~/Documents --db ~/fileledger/catalog.sqlite3 --device workstation --volume workstation-documents
fileledger stats --db ~/fileledger/catalog.sqlite3
fileledger duplicates --db ~/fileledger/catalog.sqlite3 --locations
```

The second scan of unchanged files reuses the `(mount, relative path, size, mtime_ns)` cache and avoids hashing those files again:

```bash
fileledger scan ~/Documents --db ~/fileledger/catalog.sqlite3 --device workstation --volume workstation-documents
```

Use `--rehash` when you explicitly want every file read and hashed again.

## Cross-PC workflow

On PC A:

```bash
fileledger scan ~/Documents --db ~/.local/share/fileledger/local.sqlite3 --device pc-a --volume pc-a-documents
fileledger export pc-a.jsonl --db ~/.local/share/fileledger/local.sqlite3 --device pc-a
```

On PC B:

```bash
fileledger scan ~/Documents --db ~/.local/share/fileledger/local.sqlite3 --device pc-b --volume pc-b-documents
fileledger export pc-b.jsonl --db ~/.local/share/fileledger/local.sqlite3 --device pc-b
```

On the machine holding the central catalog:

```bash
fileledger init --db catalog.sqlite3
fileledger import pc-a.jsonl --db catalog.sqlite3
fileledger import pc-b.jsonl --db catalog.sqlite3
fileledger duplicates --db catalog.sqlite3 --locations
```

For an external disk that moves between machines, supply the **same `--volume` key** on every PC. FileLedger then knows it is the same logical volume mounted on different devices.

Do not put the live SQLite catalog on SMB/NFS/Dropbox/Syncthing and let several machines write it concurrently. The JSONL bundle flow is the MVP synchronization boundary. A later API service can replace this without changing the content/location model.

## Classification

Copy the starter taxonomy:

```bash
cp fileledger/taxonomy.example.toml taxonomy.toml
```

Then run:

```bash
fileledger classify taxonomy.toml --db catalog.sqlite3 --limit 50
```

Classification is keyed by `(content_id, taxonomy_fingerprint)`. If the same exact content appears again, it is already classified. If you change the taxonomy, its fingerprint changes and the content becomes eligible for reclassification under the new taxonomy.

The MVP extracts text from common text/code files and DOCX using the standard library. PDF text extraction uses PyMuPDF from the `jev` extra. Scanned PDFs without a text layer are not OCR'd yet.

## Useful commands

```text
fileledger init
fileledger scan PATH
fileledger stats
fileledger duplicates [--locations]
fileledger export BUNDLE.jsonl
fileledger import BUNDLE.jsonl
fileledger classify taxonomy.toml
fileledger show HASH_PREFIX
fileledger taxonomy-example
fileledger --version
```

## Database model

- `contents`: unique hash + intrinsic metadata
- `devices`: logical PCs
- `volumes`: logical disks/storage sets
- `mounts`: where a volume was mounted on a device
- `locations`: path -> content identity
- `scan_runs`: scan counters/history
- `classifications`: semantic result attached to unique content

The important relation is:

```text
contents (1) <---- (many) locations
```

That is what makes duplicate detection and classification reuse work.

## Scaling notes

A million rows is not inherently a problem for SQLite. The expensive part is filesystem traversal and reading bytes for first-time hashes. FileLedger therefore:

- uses binary digests in SQLite;
- indexes content hashes and location/content relations;
- hashes streams in chunks;
- reuses unchanged location metadata on later scans;
- commits batches during large scans;
- deduplicates hard-linked files within a scan by inode/size/mtime where available;
- stores file binaries outside SQLite.

For a future multi-writer system, keep SQLite behind a single service process or move the catalog to PostgreSQL. Do not have many PCs directly write one SQLite file over a network filesystem.

## Current MVP limitations

- Exact duplicates only; no perceptual/near-duplicate matching yet.
- No automatic move/rename/delete operations.
- No OCR yet.
- JSONL bundles are full exports, not incremental event streams.
- Recoverable-byte estimates count duplicate paths and may overstate space when hard links are involved.
- Device and volume identity are explicit logical keys; automatic filesystem UUID discovery is a later feature.

## Tests

```bash
pytest
ruff check .
```
