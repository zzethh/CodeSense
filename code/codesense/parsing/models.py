from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional

from ..repository.models import Category


@dataclass
class Chunk:
    file: str
    kind: str
    text: str
    start_line: Optional[int] = None
    end_line: Optional[int] = None
    page: Optional[int] = None
    title: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
    id: str = ""


@dataclass
class Symbol:
    name: str
    qualified_name: str
    kind: str
    file: str
    start_line: Optional[int]
    end_line: Optional[int]
    signature: str = ""
    docstring: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Ref:
    kind: str
    target: str
    file: str
    line: Optional[int] = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParsedFile:
    path: str
    category: Category
    parser: str
    chunks: list[Chunk] = field(default_factory=list)
    symbols: list[Symbol] = field(default_factory=list)
    refs: list[Ref] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["category"] = self.category.value
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ParsedFile":
        return cls(path=d["path"], category=Category(d["category"]), parser=d["parser"],
                   chunks=[Chunk(**c) for c in d["chunks"]], symbols=[Symbol(**s) for s in d["symbols"]],
                   refs=[Ref(**r) for r in d["refs"]], meta=d["meta"], error=d["error"])
