from __future__ import annotations

import fnmatch
import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from ..normalize import load_normalized
from ..normalize.models import DocChunk, Entity, Relationship
from ..repository import RepositoryManager, State
from ..repository.errors import InvalidRepositoryInput
from .bm25 import BM25Index
from .graph import CodeGraph
from .vector import Embedder, VectorIndex


@dataclass
class Filters:

    categories: Optional[set[str]] = None
    kinds: Optional[set[str]] = None
    languages: Optional[set[str]] = None
    entity_types: Optional[set[str]] = None
    file_glob: Optional[str] = None
    include_tests: bool = True


@dataclass
class Hit:
    chunk: DocChunk
    score: float
    source: str


@dataclass
class KnowledgeBase:
    repo_id: str
    chunks: dict[str, DocChunk]
    entities: dict[str, Entity]
    relationships: list[Relationship]
    graph: CodeGraph
    bm25: BM25Index
    vector: Optional[VectorIndex] = None
    source_dir: Optional[Path] = None
    info: dict = field(default_factory=dict)
    _by_entity: dict[str, list[str]] = field(default_factory=dict)

    @classmethod
    def build(cls, manager: RepositoryManager, repo_id: str, embedder: Optional[Embedder] = None,
              force: bool = False) -> "KnowledgeBase":
        manager.set_status(repo_id, State.INDEXING, "Building graph, keyword and vector indexes.")
        rd = manager.repo_dir(repo_id)
        idx_dir = rd / "index"
        idx_dir.mkdir(exist_ok=True)
        t0 = time.time()
        n = load_normalized(manager, repo_id)
        key = hashlib.sha256((rd / "chunks.jsonl").read_bytes()).hexdigest()
        info: dict = {"chunks": len(n.chunks), "entities": len(n.entities)}

        graph = CodeGraph(n.entities, n.relationships)
        info["graph"] = graph.stats()

        t = time.time()
        bm25 = None if force else BM25Index.load(idx_dir / "bm25.pkl", key)
        info["bm25_cached"] = bm25 is not None
        if bm25 is None:
            bm25 = BM25Index().build(n.chunks)
            bm25.save(idx_dir / "bm25.pkl", key)
        info["bm25_seconds"] = round(time.time() - t, 2)

        vector = None
        if embedder is not None:
            t = time.time()
            vector = VectorIndex(idx_dir / "chroma", embedder)
            info["vector"] = {**vector.sync(n.chunks), "model": embedder.name, "total": vector.count(),
                              "seconds": round(time.time() - t, 1)}
        info["total_seconds"] = round(time.time() - t0, 2)
        (idx_dir / "index_info.json").write_text(json.dumps(info, indent=2))
        prev = manager.get_status(repo_id)
        manager.set_status(repo_id, State.READY, "Repository is indexed and ready for questions.",
                           summary={**prev.summary, "index": info})
        kb = cls(repo_id, {c.id: c for c in n.chunks}, graph.entities, n.relationships, graph, bm25, vector,
                 manager.source_dir(repo_id), info)
        for c in n.chunks:
            kb._by_entity.setdefault(c.entity_id, []).append(c.id)
        return kb

    def get_chunk(self, chunk_id: str) -> Optional[DocChunk]:
        return self.chunks.get(chunk_id)

    def get_entity(self, entity_id: str) -> Optional[Entity]:
        return self.entities.get(entity_id)

    def chunks_for_entity(self, entity_id: str) -> list[DocChunk]:
        return [self.chunks[i] for i in self._by_entity.get(entity_id, [])]

    def _allow(self, f: Optional[Filters]):
        if f is None:
            return None

        def allow(chunk_id: str) -> bool:
            c = self.chunks[chunk_id]
            if f.categories and c.category not in f.categories:
                return False
            if f.kinds and c.kind not in f.kinds:
                return False
            if f.languages and c.language not in f.languages:
                return False
            if f.file_glob and not fnmatch.fnmatch(c.file, f.file_glob):
                return False
            if f.entity_types and self.entities[c.entity_id].type not in f.entity_types:
                return False
            if not f.include_tests and self.entities[f"file:{c.file}"].meta.get("is_test"):
                return False
            return True
        return allow

    def search_keyword(self, query: str, k: int = 10, filters: Optional[Filters] = None) -> list[Hit]:
        return [Hit(self.chunks[i], s, "bm25") for i, s in self.bm25.search(query, k, self._allow(filters))]

    def search_vector(self, query: str, k: int = 10, filters: Optional[Filters] = None) -> list[Hit]:
        if self.vector is None:
            return []
        return [Hit(self.chunks[i], s, "vector") for i, s in self.vector.search(query, k, self._allow(filters))]

    def snippet(self, file: str, start: int, end: int) -> str:
        fe = self.entities.get(f"file:{file}")
        if fe is None or self.source_dir is None:
            raise InvalidRepositoryInput(f"Unknown file in this repository: {file!r}")
        total = fe.end_line or 0
        if not total or not (1 <= start <= end <= total):
            raise InvalidRepositoryInput(f"Line range {start}-{end} is outside {file} (1-{total}).")
        lines = (self.source_dir / file).read_text(encoding="utf-8", errors="replace").split("\n")
        return "\n".join(lines[start - 1:end])

    def stats(self) -> dict:
        return {**self.info, "vector_enabled": self.vector is not None}
