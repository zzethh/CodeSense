from pathlib import Path

from codesense.parsing import parse_file
from codesense.repository.filters import classify, language_for
from codesense.repository.models import FileRecord


def parse_text_file(tmp_path: Path, rel: str, content, binary=False):
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    data = content if binary else content.encode()
    p.write_bytes(data)
    cat = classify(rel, data[:8192])
    assert cat is not None, f"{rel} not classified"
    rec = FileRecord(rel, cat, language_for(rel), len(data), "x", None if binary else data.count(b"\n"))
    return parse_file(p, rec)
