from __future__ import annotations

from collections import deque
from typing import Iterable, Optional

import networkx as nx

from ..normalize.models import CONFIDENCE_RANK, Entity, Rel, Relationship

DEPENDENCY_RELS = (Rel.CALLS, Rel.IMPORTS, Rel.INHERITS, Rel.MAPS_TO, Rel.USES_SCHEMA, Rel.FOREIGN_KEY)


class CodeGraph:
    def __init__(self, entities: Iterable[Entity], relationships: Iterable[Relationship]):
        self.g = nx.MultiDiGraph()
        self.entities: dict[str, Entity] = {}
        for e in entities:
            self.entities[e.id] = e
            self.g.add_node(e.id)
        for r in relationships:
            if r.src in self.entities and r.dst in self.entities:
                self.g.add_edge(r.src, r.dst, key=r.type, **r.meta)
        self._by_name: dict[str, list[str]] = {}
        for e in self.entities.values():
            self._by_name.setdefault(e.name.lower(), []).append(e.id)
            self._by_name.setdefault(e.qualified_name.lower(), []).append(e.id)

    def find(self, query: str, types: Optional[Iterable[str]] = None, limit: int = 20) -> list[Entity]:
        q, types = query.lower().strip(), set(types or [])
        exact = list(dict.fromkeys(self._by_name.get(q, [])))
        out = [self.entities[i] for i in exact]
        if len(out) < limit:
            seen = set(exact)
            for e in self.entities.values():
                if e.id not in seen and q in e.qualified_name.lower() and e.type not in ("directory",):
                    out.append(e)
                    seen.add(e.id)
                    if len(out) >= limit * 3:
                        break
        if types:
            out = [e for e in out if e.type in types]
        out.sort(key=lambda e: (e.qualified_name.lower() != q and e.name.lower() != q, len(e.qualified_name)))
        return out[:limit]

    def neighbors(self, node: str, rel_types: Optional[Iterable[str]] = None, direction: str = "out",
                  min_confidence: str = "low") -> list[tuple[str, str, dict]]:
        types = set(rel_types or [])
        floor = CONFIDENCE_RANK[min_confidence]
        out: list[tuple[str, str, dict]] = []
        if direction in ("out", "both"):
            out += [(v, k, d) for _, v, k, d in self.g.out_edges(node, keys=True, data=True)]
        if direction in ("in", "both"):
            out += [(u, k, d) for u, _, k, d in self.g.in_edges(node, keys=True, data=True)]
        return [(o, k, d) for o, k, d in out
                if (not types or k in types) and CONFIDENCE_RANK.get(d.get("confidence", "high"), 3) >= floor]

    def traverse(self, starts: Iterable[str], rel_types: Optional[Iterable[str]] = None, depth: int = 2,
                 direction: str = "out", min_confidence: str = "low", limit: int = 500) -> list[dict]:
        seen = set(starts)
        queue = deque((s, 0) for s in seen)
        found: list[dict] = []
        while queue and len(found) < limit:
            node, d = queue.popleft()
            if d >= depth:
                continue
            for other, rel, meta in self.neighbors(node, rel_types, direction, min_confidence):
                if other in seen:
                    continue
                seen.add(other)
                found.append({"id": other, "depth": d + 1,
                              "via": {"from": node, "rel": rel, "confidence": meta.get("confidence")}})
                queue.append((other, d + 1))
        return found

    def callers(self, node: str, depth: int = 1, min_confidence: str = "low") -> list[dict]:
        return self.traverse([node], [Rel.CALLS], depth, "in", min_confidence)

    def callees(self, node: str, depth: int = 1, min_confidence: str = "low") -> list[dict]:
        return self.traverse([node], [Rel.CALLS], depth, "out", min_confidence)

    def _members(self, node: str) -> set[str]:
        members, stack = {node}, [node]
        while stack:
            for child, _, _ in self.neighbors(stack.pop(), [Rel.CONTAINS], "out"):
                if self.entities[child].type not in ("directory", "file") and child not in members:
                    members.add(child)
                    stack.append(child)
        return members

    def impact(self, node: str, depth: int = 3, min_confidence: str = "medium") -> list[dict]:
        starts = self._members(node)
        e = self.entities[node]
        if e.file and e.type != "file" and f"file:{e.file}" in self.entities:
            starts.add(f"file:{e.file}")
        hits = self.traverse(starts, DEPENDENCY_RELS, depth, "in", min_confidence)
        starts.add(node)
        return [h for h in hits if h["id"] not in starts and self.entities[h["id"]].type != "external_module"]

    def path(self, a: str, b: str, rel_types: Optional[Iterable[str]] = None, cutoff: int = 6) -> Optional[list[dict]]:
        types = set(rel_types or [])
        weak = {Rel.CONTAINS: 2, Rel.MENTIONS: 1}
        view = nx.Graph()
        for u, v, k in self.g.edges(keys=True):
            if types and k not in types:
                continue
            if not view.has_edge(u, v) or weak.get(view[u][v]["rel"], 0) > weak.get(k, 0):
                view.add_edge(u, v, rel=k)
        try:
            nodes = nx.shortest_path(view, a, b)
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return None
        if len(nodes) - 1 > cutoff:
            return None
        return [{"id": nodes[0], "rel": None}] + [{"id": n, "rel": view[nodes[i]][n]["rel"]} for i, n in enumerate(nodes[1:])]

    def stats(self) -> dict:
        types: dict[str, int] = {}
        for _, _, k in self.g.edges(keys=True):
            types[k] = types.get(k, 0) + 1
        return {"nodes": self.g.number_of_nodes(), "edges": self.g.number_of_edges(), "edges_by_type": types}
