from __future__ import annotations

import posixpath
import re
from typing import Optional

from ..parsing.models import ParsedFile
from ..repository.models import Category
from .entities import CODE_KINDS, Catalog
from .models import Rel

_BACKTICK = re.compile(r"`([^`\n]{2,120})`")
_PATH_TOKEN = re.compile(r"[\w@./\-]+\.[A-Za-z0-9]{1,5}\b")
_BARE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{4,}\b")
_ORM = re.compile(r"""(?:__tablename__|db_table)\s*=\s*["']([\w.]+)["']""")
_SKIP_FRAME = ("site-packages", "dist-packages", "node_modules", "<frozen", "/usr/lib", "/usr/local/lib", "python3.")
_PARAM = re.compile(r"\{[^}]*\}|<[^>]*>|:\w+")
_MENTION_KINDS = {"doc_section", "text", "pdf_page"}
MAX_MENTIONS_PER_CHUNK = 40
_DEPICT_PRIORITY = {"class": 0, "table": 1, "file": 2, "directory": 3}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _distinctive(name: str) -> bool:
    return len(name) >= 5 and ("_" in name.strip("_") or (name[0].isalpha() and any(c.isupper() for c in name[1:])
                                                          and any(c.islower() for c in name)))


class Linker:
    def __init__(self, cat: Catalog, parsed: list[ParsedFile]):
        self.cat, self.parsed = cat, parsed
        self.qn_all: dict[str, list[str]] = {}
        for e in cat.entities.values():
            if e.type in CODE_KINDS + ("table", "endpoint", "schema") and e.file:
                self.qn_all.setdefault(e.qualified_name, []).append(e.id)

    def run(self) -> None:
        self.images_and_links()
        self.depicts()
        self.mentions()
        self.sql()
        self.api_schema_refs()
        self.api_implementations()
        self.orm_mappings()
        self.stack_frames()
        self.test_results()

    def images_and_links(self) -> None:
        cat = self.cat
        for pf in self.parsed:
            for ref in pf.refs:
                if ref.kind not in ("image", "link") or ref.meta.get("external"):
                    continue
                dst = cat.files.get(ref.target)
                if not dst and ref.meta.get("macro"):
                    found, _ = cat.idx.suffix([ref.target], near=pf.path)
                    dst = cat.files.get(found) if found else None
                if not dst:
                    cat.stats[f"{ref.kind}_target_missing"] += 1
                    continue
                if ref.kind == "image":
                    cat.image_context[cat.entities[dst].file].append(
                        {"file": pf.path, "line": ref.line, "alt": ref.meta.get("alt", ""),
                         "heading": ref.meta.get("heading", "")})
                kind = Rel.REFERENCES_IMAGE if ref.kind == "image" else Rel.LINKS_TO
                cat.rels.add(kind, cat.files[pf.path], dst, confidence="exact", via="markup", file=pf.path,
                             line=ref.line, alt=ref.meta.get("alt", ""), heading=ref.meta.get("heading", ""))

    def depicts(self) -> None:
        cat = self.cat
        index: dict[str, list[tuple[int, str]]] = {}
        for e in cat.entities.values():
            if e.type not in _DEPICT_PRIORITY or (e.type == "directory" and e.id == "dir:."):
                continue
            name = posixpath.splitext(e.name)[0] if e.type == "file" else e.name
            if len(_norm(name)) >= 4:
                index.setdefault(_norm(name), []).append((_DEPICT_PRIORITY[e.type], e.id))
        for pf in self.parsed:
            for label in pf.meta.get("label_list", []) if pf.category == Category.IMAGE else []:
                options = index.get(_norm(label))
                if not options:
                    continue
                best = min(p for p, _ in options)
                top = [i for p, i in options if p == best]
                if len(top) == 1:
                    cat.rels.add(Rel.DEPICTS, cat.files[pf.path], top[0], confidence="medium", via="diagram_label",
                                 file=pf.path, label=label)

    def _resolve_token(self, tok: str, near: str) -> Optional[tuple[str, str]]:
        cat = self.cat
        tok = tok.strip().rstrip("()").strip("'\"")
        if not tok:
            return None
        if tok in cat.files:
            return cat.files[tok], "high"
        if "/" in tok or re.search(r"\.[A-Za-z0-9]{1,5}$", tok):
            found, amb = cat.idx.suffix([tok.lstrip("./")], near=near)
            if found and not amb:
                return cat.files[found], "high"
        ids = self.qn_all.get(tok) or []
        if len(ids) != 1:
            ids = [i for i in cat.name_index.get(tok, [])] + [i for i in cat.table_index.get(tok.lower(), [])]
        ids = list(dict.fromkeys(ids))
        return (ids[0], "high") if len(ids) == 1 else None

    def mentions(self) -> None:
        cat = self.cat
        for pf in self.parsed:
            if pf.category not in (Category.DOC_CONFIG, Category.PDF):
                continue
            src = cat.files[pf.path]
            for c in pf.chunks:
                if c.kind not in _MENTION_KINDS:
                    continue
                found: dict[str, str] = {}
                for tok in _BACKTICK.findall(c.text) + _PATH_TOKEN.findall(c.text):
                    if (hit := self._resolve_token(tok, pf.path)):
                        found.setdefault(hit[0], hit[1])
                for tok in set(_BARE.findall(c.text)):
                    if _distinctive(tok) and (ids := cat.name_index.get(tok)) and len(ids) == 1:
                        found.setdefault(ids[0], "medium")
                for dst, conf in list(found.items())[:MAX_MENTIONS_PER_CHUNK]:
                    if cat.rels.has(Rel.REFERENCES_IMAGE, src, dst) or cat.rels.has(Rel.LINKS_TO, src, dst):
                        continue
                    cat.rels.add(Rel.MENTIONS, src, dst, confidence=conf, via="text", file=pf.path, line=c.start_line,
                                 title=c.title, chunk_id=c.id, page=c.page)

    def sql(self) -> None:
        cat = self.cat
        for pf in self.parsed:
            for ref in pf.refs:
                if ref.kind not in ("foreign_key", "index_on"):
                    continue
                if ref.kind == "foreign_key":
                    src = cat.qn_index.get((pf.path, ref.meta["from_table"]))
                else:
                    src = cat.qn_index.get((pf.path, ref.meta["index"]))
                dsts = list(dict.fromkeys(cat.table_index.get(ref.target, []) + cat.table_index.get(ref.target.split(".")[-1], [])))
                same_file = [d for d in dsts if cat.entities[d].file == pf.path]
                dst = same_file[0] if same_file else (dsts[0] if len(dsts) == 1 else None)
                if not src or not dst:
                    cat.stats[f"{ref.kind}_unresolved"] += 1
                    continue
                if ref.kind == "foreign_key":
                    cat.rels.add(Rel.FOREIGN_KEY, src, dst, confidence="exact", via="ddl", file=pf.path, line=ref.line,
                                 columns=ref.meta.get("columns"), ref_columns=ref.meta.get("ref_columns"))
                else:
                    cat.rels.add(Rel.INDEX_ON, src, dst, confidence="exact", via="ddl", file=pf.path, line=ref.line)

    def api_schema_refs(self) -> None:
        cat = self.cat
        for pf in self.parsed:
            for ref in pf.refs:
                if ref.kind != "schema_ref":
                    continue
                src = cat.qn_index.get((pf.path, ref.meta["from"]))
                dst = cat.qn_index.get((pf.path, ref.target))
                if src and dst:
                    cat.rels.add(Rel.USES_SCHEMA, src, dst, confidence="exact", via="$ref", file=pf.path, line=ref.line)

    def api_implementations(self) -> None:
        cat = self.cat
        handlers = [e for e in cat.entities.values()
                    if e.type in ("function", "method") and not e.meta.get("is_test")]
        by_route: list[tuple[str, str, str]] = []
        for h in handlers:
            for r in h.meta.get("routes", []):
                by_route.append((r["method"], _PARAM.sub("{}", r["path"]).rstrip("/"), h.id))
        for ep in [e for e in cat.entities.values() if e.type == "endpoint"]:
            method, _, path = ep.qualified_name.partition(" ")
            spec_path = _PARAM.sub("{}", path).rstrip("/")
            op_id = ep.meta.get("operationId")
            hits = [(i, "operationId", "high") for i in cat.name_index.get(op_id, [])
                    if cat.entities[i].type in ("function", "method") and not cat.entities[i].meta.get("is_test")] if op_id else []
            if len(hits) != 1:
                exact = [(i, "route", "high") for m, p, i in by_route if m == method and p == spec_path]
                suffix = [(i, "route_suffix", "medium") for m, p, i in by_route
                          if m == method and p not in ("", "/") and spec_path.endswith(p) and p != spec_path]
                hits = exact if len(exact) == 1 else (suffix if not exact and len(suffix) == 1 else hits)
            if len(hits) == 1:
                cat.rels.add(Rel.IMPLEMENTS, hits[0][0], ep.id, confidence=hits[0][2], via=hits[0][1])
            else:
                cat.stats["endpoints_unmatched" if not hits else "endpoints_ambiguous"] += 1

    def orm_mappings(self) -> None:
        cat = self.cat
        for pf in self.parsed:
            for c in pf.chunks:
                sym = c.meta.get("symbol")
                if c.kind != "class" or not sym or not (m := _ORM.search(c.text)):
                    continue
                owner = sym[: -len(".Meta")] if sym.endswith(".Meta") else sym
                cls, tables = cat.qn_index.get((pf.path, owner)), cat.table_index.get(m.group(1).lower(), [])
                if cls and len(tables) == 1:
                    cat.rels.add(Rel.MAPS_TO, cls, tables[0], confidence="high", via="__tablename__",
                                 file=pf.path, line=c.start_line)

    def _frame_file(self, target: str, function: str, near: str) -> Optional[str]:
        t = target.replace("\\", "/")
        if any(s in t for s in _SKIP_FRAME):
            return None
        cat = self.cat
        ext = posixpath.splitext(t)[1]
        if "." in function and ext in (".java", ".kt", ".cs"):
            cls_path = "/".join(function.split(".")[:-1]).split("$")[0]
            found, _ = cat.idx.suffix([cls_path + ext], near=near)
            if found:
                return found
        parts = [p for p in t.split("/") if p not in ("", ".")]
        for k in range(len(parts), 0, -1):
            tail = "/".join(parts[-k:])
            hits = [p for p in cat.idx.by_name.get(parts[-1], []) if p == tail or p.endswith("/" + tail)]
            if len(hits) == 1:
                return hits[0]
            if hits:
                return max(hits, key=lambda p: len(posixpath.commonpath([posixpath.dirname(p) or ".", posixpath.dirname(near) or "."])))
        return None

    def stack_frames(self) -> None:
        cat = self.cat
        for pf in self.parsed:
            for ref in pf.refs:
                if ref.kind != "stack_frame":
                    continue
                src = (f"log_event:{pf.path}:{ref.line}" if f"log_event:{pf.path}:{ref.line}" in cat.entities else
                       next((e.id for e in cat.by_file.get(pf.path, []) if e.type == "test_case" and e.start_line == ref.line), None)
                       or cat.files[pf.path])
                f = self._frame_file(ref.target, ref.meta.get("function") or "", pf.path)
                if not f:
                    cat.stats["frames_unresolved"] += 1
                    continue
                line_no = ref.meta.get("line_no") or 0
                sym = cat.enclosing(f, line_no, kinds=("function", "method"))
                cat.rels.add(Rel.FAILS_AT, src, sym.id if sym else cat.files[f],
                             confidence="high" if sym else "medium", via="stack_frame", file=pf.path, line=ref.line,
                             code_file=f, code_line=line_no, frame_function=ref.meta.get("function"),
                             exception=ref.meta.get("exception"))
                cat.stats["frames_resolved"] += 1

    def test_results(self) -> None:
        cat = self.cat
        for pf in self.parsed:
            for ref in pf.refs:
                if ref.kind != "test_ref":
                    continue
                src = next((e.id for e in cat.by_file.get(pf.path, []) if e.type == "test_case" and e.start_line == ref.line), None)
                parts, test = (ref.meta.get("classname") or ref.target).split("."), ref.meta.get("test", "")
                variants = [(parts[:-1], parts[-1]), (parts, None), (parts, parts[-1])]
                dst = None
                for mod, cls in variants:
                    if not mod:
                        continue
                    for ext in (".py", ".java", ".kt"):
                        f, _ = cat.idx.suffix(["/".join(mod) + ext], near=pf.path)
                        if f and (dst := cat.qn_index.get((f, f"{cls}.{test}" if cls else test))):
                            break
                    if dst:
                        break
                if src and dst:
                    cat.rels.add(Rel.RESULT_FOR, src, dst, confidence="high", via="classname", file=pf.path, line=ref.line)
                else:
                    cat.stats["tests_unmatched"] += 1
