from __future__ import annotations

import math
import pickle
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Callable, Optional, Sequence

from ..normalize.models import DocChunk

_WORD = re.compile(r"[A-Za-z0-9]+")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_STOP = frozenset("a an the of to in is it and or for on at by be as with this that from are was".split())


def tokenize(text: str) -> list[str]:
    out: list[str] = []
    for word in _WORD.findall(text):
        low = word.lower()
        parts = [p.lower() for p in _CAMEL.findall(word)]
        if len(parts) > 1:
            out.append(low)
            out += parts
        elif low not in _STOP:
            out.append(low)
    return out


class BM25Index:
    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.ids: list[str] = []
        self.postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        self.lengths: list[int] = []
        self.avg_len = 0.0

    @staticmethod
    def doc_tokens(chunk: DocChunk) -> list[str]:
        return tokenize(chunk.search_text) + tokenize(chunk.title) * 2

    def build(self, chunks: Sequence[DocChunk]) -> "BM25Index":
        self.ids = [c.id for c in chunks]
        self.postings = defaultdict(list)
        self.lengths = []
        for i, c in enumerate(chunks):
            toks = self.doc_tokens(c)
            self.lengths.append(len(toks))
            for term, tf in Counter(toks).items():
                self.postings[term].append((i, tf))
        self.avg_len = sum(self.lengths) / max(1, len(self.lengths))
        return self

    def search(self, query: str, k: int = 10, allow: Optional[Callable[[str], bool]] = None) -> list[tuple[str, float]]:
        n = len(self.ids)
        scores: dict[int, float] = defaultdict(float)
        for term in set(tokenize(query)):
            plist = self.postings.get(term)
            if not plist:
                continue
            idf = math.log(1 + (n - len(plist) + 0.5) / (len(plist) + 0.5))
            for doc, tf in plist:
                norm = tf + self.k1 * (1 - self.b + self.b * self.lengths[doc] / self.avg_len)
                scores[doc] += idf * tf * (self.k1 + 1) / norm
        ranked = sorted(scores.items(), key=lambda x: -x[1])
        out = []
        for doc, s in ranked:
            if allow is None or allow(self.ids[doc]):
                out.append((self.ids[doc], round(s, 4)))
                if len(out) >= k:
                    break
        return out

    def save(self, path: Path, key: str) -> None:
        with open(path, "wb") as fh:
            pickle.dump({"key": key, "k1": self.k1, "b": self.b, "ids": self.ids, "postings": dict(self.postings),
                         "lengths": self.lengths, "avg_len": self.avg_len}, fh)

    @classmethod
    def load(cls, path: Path, key: str) -> Optional["BM25Index"]:
        try:
            with open(path, "rb") as fh:
                d = pickle.load(fh)
        except (OSError, pickle.UnpicklingError, EOFError):
            return None
        if d.get("key") != key:
            return None
        idx = cls(d["k1"], d["b"])
        idx.ids, idx.lengths, idx.avg_len = d["ids"], d["lengths"], d["avg_len"]
        idx.postings = defaultdict(list, d["postings"])
        return idx
