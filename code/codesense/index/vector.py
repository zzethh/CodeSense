from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Callable, Optional, Protocol, Sequence

from ..normalize.models import DocChunk

MAX_EMBED_CHARS = 2000
_BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class VectorUnavailable(RuntimeError):
    pass


class Embedder(Protocol):
    name: str

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


class SentenceTransformerEmbedder:

    def __init__(self, model: str = "BAAI/bge-small-en-v1.5", device: Optional[str] = None, batch_size: int = 64):
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise VectorUnavailable("pip install sentence-transformers to enable vector search") from exc
        self.name, self.batch_size = model, batch_size
        self._model = SentenceTransformer(model, device=device)
        self._query_prefix = _BGE_QUERY_PREFIX if "bge" in model.lower() else ""

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return self._model.encode(list(texts), batch_size=self.batch_size, normalize_embeddings=True,
                                  show_progress_bar=False).tolist()

    def embed_query(self, text: str) -> list[float]:
        return self.embed([self._query_prefix + text])[0]


def _content_hash(chunk: DocChunk) -> str:
    return hashlib.sha1(chunk.search_text.encode("utf-8", errors="replace")).hexdigest()[:16]


class VectorIndex:
    def __init__(self, path: Path, embedder: Embedder):
        try:
            import chromadb
        except ImportError as exc:
            raise VectorUnavailable("pip install chromadb to enable vector search") from exc
        self.embedder = embedder
        self._client = chromadb.PersistentClient(path=str(path))
        name = re.sub(r"[^A-Za-z0-9_-]", "_", embedder.name)[:60].strip("_-") or "chunks"
        self._col = self._client.get_or_create_collection(f"chunks_{name}", metadata={"hnsw:space": "cosine"})

    def _existing(self) -> dict[str, str]:
        out: dict[str, str] = {}
        offset, page = 0, 5000
        while True:
            got = self._col.get(include=["metadatas"], limit=page, offset=offset)
            for i, m in zip(got["ids"], got["metadatas"]):
                out[i] = (m or {}).get("h", "")
            if len(got["ids"]) < page:
                return out
            offset += page

    def sync(self, chunks: Sequence[DocChunk], batch: int = 256,
             progress: Optional[Callable[[int, int], None]] = None) -> dict:
        existing = self._existing()
        wanted = {c.id: c for c in chunks}
        stale = [i for i in existing if i not in wanted]
        for s in range(0, len(stale), 5000):
            self._col.delete(ids=stale[s:s + 5000])
        todo = [c for c in chunks if existing.get(c.id) != _content_hash(c)]
        for s in range(0, len(todo), batch):
            part = todo[s:s + batch]
            self._col.upsert(
                ids=[c.id for c in part],
                embeddings=self.embedder.embed([c.search_text[:MAX_EMBED_CHARS] for c in part]),
                metadatas=[{"h": _content_hash(c), "file": c.file, "kind": c.kind, "category": c.category,
                            "language": c.language or ""} for c in part])
            if progress:
                progress(min(s + batch, len(todo)), len(todo))
        return {"added": len(todo), "skipped": len(chunks) - len(todo), "removed": len(stale)}

    def count(self) -> int:
        return self._col.count()

    def search(self, query: str, k: int = 10, allow: Optional[Callable[[str], bool]] = None,
               overfetch: int = 5) -> list[tuple[str, float]]:
        n = min(max(1, self.count()), k * (overfetch if allow else 1))
        res = self._col.query(query_embeddings=[self.embedder.embed_query(query)], n_results=n)
        out = [(i, round(1.0 - d, 4)) for i, d in zip(res["ids"][0], res["distances"][0])
               if allow is None or allow(i)]
        return out[:k]
