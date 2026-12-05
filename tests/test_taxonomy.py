from pathlib import Path

from fileledger.taxonomy import load_taxonomy


def test_taxonomy_fingerprint_is_stable(tmp_path: Path) -> None:
    path = tmp_path / "taxonomy.toml"
    path.write_text(
        """[taxonomy]
name='x'
min_confidence=0.8

[[categories]]
id='a'
description='A'

[[categories]]
id='b'
description='B'
""",
        encoding="utf-8",
    )
    first = load_taxonomy(path)
    second = load_taxonomy(path)
    assert first.fingerprint == second.fingerprint
    assert first.name == "x"
