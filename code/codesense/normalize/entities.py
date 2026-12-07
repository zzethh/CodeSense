from __future__ import annotations

import posixpath
import re
from collections import Counter, defaultdict
from typing import Iterable, Optional

from ..parsing.models import ParsedFile
from ..repository.models import FileRecord
from .models import Entity, Rel, RelationshipStore

CODE_KINDS = ("function", "method", "class")
_TEST_DIRS = {"test", "tests", "__tests__", "spec", "specs", "e2e", "testing"}
_TEST_SUFFIXES = ("_test.py", "_test.go", ".test.ts", ".test.js", ".test.tsx", ".test.jsx", ".spec.ts", ".spec.js",
                  ".spec.tsx", ".spec.jsx", "Test.java", "Tests.java", "Test.kt", "Tests.cs", "Test.php")
_ROUTE_VERB = re.compile(r"""\.(get|post|put|delete|patch|options|head)\(\s*['"]([^'"]*)['"]""")
_ROUTE_ANY = re.compile(r"""\.route\(\s*['"]([^'"]*)['"](?:.*?methods\s*=\s*\[([^\]]*)\])?""")


def is_test_path(path: str) -> bool:
    name = posixpath.basename(path)
    return (any(p.lower() in _TEST_DIRS for p in path.split("/")[:-1]) or name.startswith("test_")
            or name.endswith(_TEST_SUFFIXES))


def routes_from_decorators(decorators: list[str]) -> list[dict]:
    out = []
    for d in decorators:
        if (m := _ROUTE_VERB.search(d)):
            out.append({"method": m.group(1).upper(), "path": m.group(2)})
        elif (m := _ROUTE_ANY.search(d)):
            methods = re.findall(r"[A-Za-z]+", m.group(2) or "GET")
            out += [{"method": x.upper(), "path": m.group(1)} for x in methods]
    return out


class PathIndex:

    def __init__(self, paths: Iterable[str]):
        self.paths = set(paths)
        self.by_name: dict[str, list[str]] = defaultdict(list)
        for p in self.paths:
            self.by_name[posixpath.basename(p)].append(p)

    def exact(self, candidates: Iterable[str]) -> Optional[str]:
        return next((c for c in candidates if c in self.paths), None)

    def suffix(self, candidates: Iterable[str], near: Optional[str] = None) -> tuple[Optional[str], bool]:
        for cand in candidates:
            hits = [p for p in self.by_name.get(posixpath.basename(cand), []) if p == cand or p.endswith("/" + cand)]
            if hits:
                if len(hits) == 1 or near is None:
                    return min(hits, key=len), len(hits) > 1
                return max(hits, key=lambda p: (len(posixpath.commonpath([posixpath.dirname(p) or ".", posixpath.dirname(near) or "."])), -len(p))), True
        return None, False


class Catalog:

    def __init__(self) -> None:
        self.entities: dict[str, Entity] = {}
        self.rels = RelationshipStore()
        self.files: dict[str, str] = {}
        self.file_meta: dict[str, FileRecord] = {}
        self.by_file: dict[str, list[Entity]] = defaultdict(list)
        self.qn_index: dict[tuple[str, str], str] = {}
        self.name_index: dict[str, list[str]] = defaultdict(list)
        self.table_index: dict[str, list[str]] = defaultdict(list)
        self.idx = PathIndex([])
        self.stats: Counter = Counter()
        self.image_context: dict[str, list[dict]] = defaultdict(list)

    def add(self, e: Entity) -> Entity:
        if e.id in self.entities:
            e.id = f"{e.id}#{e.start_line}"
        self.entities[e.id] = e
        return e

    def language(self, path: str) -> Optional[str]:
        rec = self.file_meta.get(path)
        return rec.language if rec else None

    def enclosing(self, path: str, line: int, kinds=("function", "method", "class", "test_case")) -> Optional[Entity]:
        best = None
        for e in self.by_file.get(path, []):
            if e.type in kinds and e.start_line and e.end_line and e.start_line <= line <= e.end_line:
                key = (e.type == "class", e.end_line - e.start_line)
                if best is None or key < best[0]:
                    best = (key, e)
        return best[1] if best else None


def build_entities(files: dict[str, FileRecord], parsed: list[ParsedFile]) -> Catalog:
    cat = Catalog()
    cat.file_meta = files
    cat.idx = PathIndex(files)

    dirs = {"."}
    for path in files:
        d = posixpath.dirname(path)
        while d:
            dirs.add(d)
            d = posixpath.dirname(d)
    for d in sorted(dirs):
        cat.add(Entity(f"dir:{d}", "directory", posixpath.basename(d) or ".", d, d if d != "." else None))
    for d in sorted(dirs - {"."}):
        parent = posixpath.dirname(d) or "."
        cat.rels.add(Rel.CONTAINS, f"dir:{parent}", f"dir:{d}", confidence="exact")

    for pf in parsed:
        rec = files[pf.path]
        fe = cat.add(Entity(f"file:{pf.path}", "file", posixpath.basename(pf.path), pf.path, pf.path, 1, rec.lines,
                            meta={"category": rec.category.value, "language": rec.language, "size_bytes": rec.size_bytes,
                                  "sha256": rec.sha256, "is_test": is_test_path(pf.path), "parser": pf.parser,
                                  "parse_error": pf.error}))
        cat.files[pf.path] = fe.id
        cat.rels.add(Rel.CONTAINS, f"dir:{posixpath.dirname(pf.path) or '.'}", fe.id, confidence="exact")

    for pf in parsed:
        test_file = is_test_path(pf.path)
        for s in pf.symbols:
            meta = dict(s.meta)
            meta["is_test"] = test_file or s.kind == "test_case"
            decorators = meta.get("decorators") or []
            if decorators and s.kind in ("function", "method"):
                if (routes := routes_from_decorators(decorators)):
                    meta["routes"] = routes
            e = cat.add(Entity(f"{s.kind}:{pf.path}:{s.qualified_name}", s.kind, s.name, s.qualified_name, pf.path,
                               s.start_line, s.end_line, s.signature, s.docstring, meta))
            cat.by_file[pf.path].append(e)
            cat.qn_index.setdefault((pf.path, s.qualified_name), e.id)
            if s.kind in CODE_KINDS:
                cat.name_index[s.name].append(e.id)
            if s.kind == "table":
                cat.table_index[s.qualified_name].append(e.id)
                if s.name != s.qualified_name:
                    cat.table_index[s.name].append(e.id)
        for e in cat.by_file.get(pf.path, []):
            parent = None
            if "." in e.qualified_name and e.type in ("method", "function", "class"):
                parent = cat.qn_index.get((pf.path, e.qualified_name.rsplit(".", 1)[0]))
            cat.rels.add(Rel.CONTAINS, parent or cat.files[pf.path], e.id, confidence="exact")

        for c in pf.chunks:
            if c.kind == "log_error":
                e = cat.add(Entity(f"log_event:{pf.path}:{c.start_line}", "log_event", c.title[:80],
                                   f"{pf.path}:{c.start_line}", pf.path, c.start_line, c.end_line,
                                   meta={k: v for k, v in c.meta.items() if v}))
                cat.by_file[pf.path].append(e)
    return cat
