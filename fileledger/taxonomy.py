"""Classification taxonomy loading and stable fingerprinting."""

from __future__ import annotations

import hashlib
import json
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Category:
    id: str
    description: str


@dataclass(frozen=True, slots=True)
class Taxonomy:
    name: str
    min_confidence: float
    categories: tuple[Category, ...]
    fingerprint: str


def load_taxonomy(path: str | Path) -> Taxonomy:
    source = Path(path).expanduser().read_bytes()
    data = tomllib.loads(source.decode("utf-8"))
    tax = data.get("taxonomy", {})
    name = str(tax.get("name", "default"))
    min_confidence = float(tax.get("min_confidence", 0.85))
    if not 0.0 <= min_confidence <= 1.0:
        raise ValueError("taxonomy.min_confidence must be between 0 and 1")
    raw_categories = data.get("categories", [])
    categories = tuple(Category(str(item["id"]), str(item["description"])) for item in raw_categories)
    if len(categories) < 2:
        raise ValueError("taxonomy requires at least two [[categories]] entries")
    ids = [category.id for category in categories]
    if len(ids) != len(set(ids)):
        raise ValueError("taxonomy category IDs must be unique")
    canonical = json.dumps(
        {
            "name": name,
            "min_confidence": min_confidence,
            "categories": [{"id": c.id, "description": c.description} for c in categories],
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return Taxonomy(name, min_confidence, categories, fingerprint)
