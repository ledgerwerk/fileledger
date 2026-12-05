"""Optional PyJev-backed classification of unique content."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from .db import Database
from .taxonomy import Taxonomy

TEXT_EXTENSIONS = {
    ".txt", ".md", ".rst", ".csv", ".json", ".toml", ".yaml", ".yml", ".xml", ".html", ".htm",
    ".py", ".js", ".ts", ".java", ".c", ".h", ".cpp", ".hpp", ".go", ".rs", ".sql", ".sh", ".ps1",
}


def _read_plain_text(path: Path, max_chars: int) -> str:
    raw = path.read_bytes()[: max_chars * 4]
    return raw.decode("utf-8", errors="replace")[:max_chars]


def _read_docx(path: Path, max_chars: int) -> str:
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("word/document.xml")
    root = ElementTree.fromstring(xml)
    parts = [node.text for node in root.iter() if node.tag.endswith("}t") and node.text]
    return "\n".join(parts)[:max_chars]


def _read_pdf(path: Path, max_chars: int) -> str:
    try:
        import fitz
    except ImportError as exc:
        raise RuntimeError("PDF extraction requires the 'jev' extra: pip install 'fileledger[jev]'") from exc
    doc = fitz.open(path)
    try:
        chunks: list[str] = []
        remaining = max_chars
        for page in doc:
            if remaining <= 0:
                break
            page_text = page.get_text("text")
            chunk = page_text[:remaining]
            chunks.append(chunk)
            remaining -= len(chunk)
        return "\n".join(chunks)
    finally:
        doc.close()


def extract_text(path: Path, *, max_chars: int = 40_000) -> str | None:
    suffix = path.suffix.lower()
    try:
        if suffix in TEXT_EXTENSIONS:
            return _read_plain_text(path, max_chars)
        if suffix == ".docx":
            return _read_docx(path, max_chars)
        if suffix == ".pdf":
            return _read_pdf(path, max_chars)
    except (OSError, KeyError, zipfile.BadZipFile, ElementTree.ParseError, RuntimeError):
        return None
    return None


def _compact(text: str, max_chars: int = 40_000) -> str:
    return re.sub("\\x00", "", text)[:max_chars]


def classify_unknown(
    db: Database,
    taxonomy: Taxonomy,
    *,
    limit: int = 100,
    model: str | None = None,
    max_chars: int = 40_000,
) -> dict[str, int]:
    try:
        from pyjev import Jev
        from pyjev.recipes import classify
    except ImportError as exc:
        raise RuntimeError("Jev classification requires: pip install 'fileledger[jev]'") from exc

    counters = {"classified": 0, "review": 0, "other": 0, "skipped": 0}
    candidates = db.classification_candidates(taxonomy.fingerprint, limit=max(limit * 5, limit))
    processed = 0
    with Jev(model=model) as jev:
        for row in candidates:
            if processed >= limit:
                break
            content_id = int(row["content_id"])
            path = next((p for p in db.accessible_paths_for_content(content_id) if p.is_file()), None)
            if path is None:
                counters["skipped"] += 1
                continue
            text = extract_text(path, max_chars=max_chars)
            if not text or not text.strip():
                counters["skipped"] += 1
                continue
            processed += 1
            task = (
                "Classify this file by its substantive content. Prefer the narrowest supplied category.\n"
                f"Filename: {path.name}\nMIME: {row['mime_type'] or 'unknown'}\n"
                f"Content excerpt:\n{_compact(text, max_chars)}"
            )
            result = classify(
                jev,
                task,
                [(category.id, category.description) for category in taxonomy.categories],
                include_other=True,
                min_confidence=taxonomy.min_confidence,
                model=model,
            )
            selected_probability = None
            if result.selected_id is not None:
                selected_probability = next(
                    (label.probability for label in result.labels if label.id == result.selected_id), None
                )
            elif getattr(result.decision, "confidence", None) is not None:
                selected_probability = float(result.decision.confidence)
            db.record_classification(
                content_id=content_id,
                taxonomy_fingerprint=taxonomy.fingerprint,
                taxonomy_name=taxonomy.name,
                category=result.selected_id,
                confidence=selected_probability,
                action=result.action,
                backend="pyjev",
                model=model,
                details=result.to_dict(),
            )
            if result.action == "selected":
                counters["classified"] += 1
            elif result.action == "other":
                counters["other"] += 1
            else:
                counters["review"] += 1
    return counters
