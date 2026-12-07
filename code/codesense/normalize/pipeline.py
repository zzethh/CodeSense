from __future__ import annotations

import json
import os
from collections import Counter
from dataclasses import asdict
from typing import Iterator

from ..parsing import load_parsed
from ..repository import RepositoryManager, State
from .chunks import build_chunks
from .entities import build_entities
from .links import Linker
from .models import DocChunk, Entity, Normalized, Relationship
from .resolve import CodeResolver

_FILES = ("entities.jsonl", "relationships.jsonl", "chunks.jsonl")


def _write(path, rows) -> None:
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(asdict(r), ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def normalize_repository(manager: RepositoryManager, repo_id: str) -> dict:
    manifest = manager.get_manifest(repo_id)
    manager.set_status(repo_id, State.PARSED, "Normalizing entities and relationships.")
    parsed = list(load_parsed(manager, repo_id))
    cat = build_entities({f.path: f for f in manifest.files}, parsed)

    code = CodeResolver(cat, parsed)
    code.resolve_imports()
    code.resolve_inheritance()
    code.resolve_calls()
    Linker(cat, parsed).run()
    chunks = build_chunks(cat, parsed)
    rels = cat.rels.values()

    d = manager.repo_dir(repo_id)
    _write(d / "entities.jsonl", cat.entities.values())
    _write(d / "relationships.jsonl", rels)
    _write(d / "chunks.jsonl", chunks)

    summary = {
        "entities": len(cat.entities), "entities_by_type": dict(Counter(e.type for e in cat.entities.values())),
        "relationships": len(rels), "relationships_by_type": dict(Counter(r.type for r in rels)),
        "chunks": len(chunks), "unresolved": {k: v for k, v in cat.stats.items() if "unresolved" in k or "missing" in k
                                              or "unmatched" in k or "ambiguous" in k},
        "resolved": {k: v for k, v in cat.stats.items() if k.endswith("_resolved")},
    }
    prev = manager.get_status(repo_id)
    manager.set_status(repo_id, State.NORMALIZED, f"{len(cat.entities)} entities, {len(rels)} relationships, "
                       f"{len(chunks)} chunks.", summary={**prev.summary, "normalization": summary})
    return summary


def _read(path, cls) -> Iterator:
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            yield cls(**json.loads(line))


def load_normalized(manager: RepositoryManager, repo_id: str) -> Normalized:
    d = manager.repo_dir(repo_id)
    return Normalized(list(_read(d / "entities.jsonl", Entity)), list(_read(d / "relationships.jsonl", Relationship)),
                      list(_read(d / "chunks.jsonl", DocChunk)))
