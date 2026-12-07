from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional


class Rel:

    CONTAINS = "CONTAINS"
    IMPORTS = "IMPORTS"
    CALLS = "CALLS"
    INHERITS = "INHERITS"
    REFERENCES_IMAGE = "REFERENCES_IMAGE"
    LINKS_TO = "LINKS_TO"
    DEPICTS = "DEPICTS"
    MENTIONS = "MENTIONS"
    FOREIGN_KEY = "FOREIGN_KEY"
    INDEX_ON = "INDEX_ON"
    USES_SCHEMA = "USES_SCHEMA"
    MAPS_TO = "MAPS_TO"
    IMPLEMENTS = "IMPLEMENTS"
    FAILS_AT = "FAILS_AT"
    RESULT_FOR = "RESULT_FOR"


CONFIDENCE_RANK = {"exact": 4, "high": 3, "medium": 2, "low": 1}


@dataclass
class Entity:
    id: str
    type: str
    name: str
    qualified_name: str
    file: Optional[str] = None
    start_line: Optional[int] = None
    end_line: Optional[int] = None
    signature: str = ""
    docstring: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Relationship:
    type: str
    src: str
    dst: str
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class DocChunk:
    id: str
    entity_id: str
    file: str
    kind: str
    title: str
    text: str
    search_text: str
    category: str
    language: Optional[str] = None
    start_line: Optional[int] = None
    end_line: Optional[int] = None
    page: Optional[int] = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Normalized:
    entities: list[Entity]
    relationships: list[Relationship]
    chunks: list[DocChunk]


class RelationshipStore:

    def __init__(self) -> None:
        self._items: dict[tuple[str, str, str], Relationship] = {}

    def add(self, type: str, src: str, dst: str, *, confidence: str = "high", via: str = "",
            file: Optional[str] = None, line: Optional[int] = None, **meta: Any) -> None:
        if src == dst:
            return
        key = (type, src, dst)
        ev = {"file": file, "line": line} if file else None
        r = self._items.get(key)
        if r is None:
            self._items[key] = Relationship(type, src, dst, {"confidence": confidence, "via": via, "count": 1,
                                                             "evidence": [ev] if ev else [], **meta})
            return
        r.meta["count"] += 1
        if ev and len(r.meta["evidence"]) < 5 and ev not in r.meta["evidence"]:
            r.meta["evidence"].append(ev)
        if CONFIDENCE_RANK[confidence] > CONFIDENCE_RANK[r.meta["confidence"]]:
            r.meta["confidence"], r.meta["via"] = confidence, via

    def has(self, type: str, src: str, dst: str) -> bool:
        return (type, src, dst) in self._items

    def values(self) -> list[Relationship]:
        return list(self._items.values())

    def __len__(self) -> int:
        return len(self._items)


def to_dict(obj) -> dict[str, Any]:
    return asdict(obj)
