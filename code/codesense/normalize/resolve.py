from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from ..parsing.models import ParsedFile, Ref
from .entities import CODE_KINDS, Catalog
from .imports import ImportResolution, resolve_import
from .models import Entity, Rel

GENERIC_NAMES = frozenset("""get set add run main init update delete create save close open read write append items keys
values format join split strip remove pop clear copy send start stop load dump push find count index sort map filter
reduce then catch log print test setup teardown handle process execute call apply build parse render emit on off
next done error info debug warn put post patch head options toString valueOf equals hashCode""".split())


@dataclass
class Aliases:
    modules: dict[str, str] = field(default_factory=dict)
    symbols: dict[str, str] = field(default_factory=dict)


class CodeResolver:
    def __init__(self, cat: Catalog, parsed: list[ParsedFile]):
        self.cat, self.parsed = cat, parsed
        self.import_files: dict[str, set[str]] = {}
        self.import_info: dict[str, list[tuple[Ref, ImportResolution]]] = {}
        self._aliases: dict[str, Aliases] = {}

    def resolve_imports(self) -> None:
        cat = self.cat
        for pf in self.parsed:
            imported = self.import_files.setdefault(pf.path, set())
            info = self.import_info.setdefault(pf.path, [])
            for ref in pf.refs:
                if ref.kind != "import":
                    continue
                res = resolve_import(ref, pf.path, cat.language(pf.path), cat.idx)
                info.append((ref, res))
                src_id = cat.files[pf.path]
                for f in res.files:
                    imported.add(f)
                    cat.rels.add(Rel.IMPORTS, src_id, cat.files[f], confidence="medium" if res.ambiguous else "high",
                                 via=res.via, file=pf.path, line=ref.line, names=ref.meta.get("names"))
                if res.external:
                    ext_id = f"external:{res.external}"
                    if ext_id not in cat.entities:
                        cat.add(Entity(ext_id, "external_module", res.external, res.external,
                                       meta={"language": cat.language(pf.path)}))
                    cat.rels.add(Rel.IMPORTS, src_id, ext_id, confidence="high", via="external", file=pf.path, line=ref.line)
                cat.stats["imports_resolved" if (res.files or res.external) else "imports_unresolved"] += 1

    def lookup_export(self, file: str, name: str, depth: int = 3) -> Optional[str]:
        eid = self.cat.qn_index.get((file, name))
        if eid or depth == 0:
            return eid
        return self.aliases(file).symbols.get(name) if self.cat.language(file) == "python" else None

    def aliases(self, file: str) -> Aliases:
        if file in self._aliases:
            return self._aliases[file]
        al = self._aliases[file] = Aliases()
        if self.cat.language(file) != "python":
            return al
        for ref, res in self.import_info.get(file, []):
            names = ref.meta.get("names")
            if names is None:
                if res.module_file:
                    al.modules[ref.meta.get("alias") or ref.target] = res.module_file
                continue
            asn = ref.meta.get("asnames") or {}
            for n in names:
                local = asn.get(n, n)
                if n in res.submodules:
                    al.modules[local] = res.submodules[n]
                elif res.module_file and (eid := self.lookup_export(res.module_file, n, depth=2)):
                    al.symbols[local] = eid
        return al

    def _top_level(self, file: str, name: str, kinds=CODE_KINDS) -> Optional[str]:
        eid = self.cat.qn_index.get((file, name))
        return eid if eid and self.cat.entities[eid].type in kinds else None

    def _find_class(self, file: str, dotted: str) -> Optional[str]:
        parts = dotted.split(".")
        al = self.aliases(file)
        if len(parts) == 1:
            n = parts[0]
            return (self._top_level(file, n, ("class",)) or
                    (al.symbols[n] if n in al.symbols and self.cat.entities[al.symbols[n]].type == "class" else None)
                    or self._unique(n, kinds=("class",), files=self.import_files.get(file, ())))
        for k in range(len(parts) - 1, 0, -1):
            f = al.modules.get(".".join(parts[:k]))
            if f and k == len(parts) - 1:
                return self._top_level(f, parts[-1], ("class",))
        return self._unique(parts[-1], kinds=("class",), files=self.import_files.get(file, ()))

    def _unique(self, name: str, kinds=CODE_KINDS, files=None, top_level_only: bool = False) -> Optional[str]:
        ids = [i for i in self.cat.name_index.get(name, []) if self.cat.entities[i].type in kinds]
        if files is not None:
            ids = [i for i in ids if self.cat.entities[i].file in files]
        if top_level_only:
            ids = [i for i in ids if "." not in self.cat.entities[i].qualified_name]
        return ids[0] if len(ids) == 1 else None

    def _method_in_hierarchy(self, class_id: str, method: str, depth: int = 5) -> Optional[str]:
        e = self.cat.entities[class_id]
        eid = self.cat.qn_index.get((e.file, f"{e.qualified_name}.{method}"))
        if eid or depth == 0:
            return eid
        for rel in self._bases.get(class_id, []):
            if (found := self._method_in_hierarchy(rel, method, depth - 1)):
                return found
        return None

    def resolve_inheritance(self) -> None:
        self._bases: dict[str, list[str]] = {}
        for pf in self.parsed:
            for ref in pf.refs:
                if ref.kind != "inherits":
                    continue
                child = self.cat.qn_index.get((pf.path, ref.meta["class"]))
                base = self._find_class(pf.path, ref.target)
                if child and base:
                    self._bases.setdefault(child, []).append(base)
                    self.cat.rels.add(Rel.INHERITS, child, base, confidence="high", via="resolved_base",
                                      file=pf.path, line=ref.line)
                    self.cat.stats["inherits_resolved"] += 1
                else:
                    self.cat.stats["inherits_unresolved"] += 1

    def resolve_calls(self) -> None:
        cat = self.cat
        for pf in self.parsed:
            for ref in pf.refs:
                if ref.kind != "call":
                    continue
                caller_qn = ref.meta["caller"]
                caller = cat.qn_index.get((pf.path, caller_qn))
                hit = self._resolve_call(pf.path, caller_qn, ref.target, ref.meta.get("receiver_type"))
                if not caller or not hit:
                    cat.stats["calls_unresolved"] += 1
                    continue
                callee, via, conf = hit
                if callee == caller and (cat.entities[caller].type == "method" or via != "same_file"):
                    continue
                cat.rels.add(Rel.CALLS, caller, callee, confidence=conf, via=via, file=pf.path, line=ref.line)
                cat.stats["calls_resolved"] += 1

    def _resolve_call(self, file: str, caller_qn: str, target: str,
                      receiver_type: Optional[str] = None) -> Optional[tuple[str, str, str]]:
        cat = self.cat
        parts = target.split(".")
        caller_cls = caller_qn.rsplit(".", 1)[0] if "." in caller_qn else None
        cls_id = cat.qn_index.get((file, caller_cls)) if caller_cls else None
        al = self.aliases(file)
        imported = self.import_files.get(file, set())

        if len(parts) == 1:
            n = parts[0]
            if caller_cls and (eid := cat.qn_index.get((file, f"{caller_cls}.{n}"))):
                return eid, "sibling_method", "high"
            if (eid := self._top_level(file, n)):
                return eid, "same_file", "high"
            if n in al.symbols:
                return al.symbols[n], "import", "high"
            if (eid := self._unique(n, files=imported, top_level_only=True) or self._unique(n, files=imported)):
                return eid, "imported_file", "medium"
            if n not in GENERIC_NAMES and (eid := self._unique(n)):
                return eid, "unique_name", "low"
            return None

        head, last = parts[0], parts[-1]
        if head in ("self", "cls") and len(parts) == 2 and cls_id:
            eid = self._method_in_hierarchy(cls_id, last)
            return (eid, "self", "high") if eid else None
        for k in range(len(parts) - 1, 0, -1):
            f = al.modules.get(".".join(parts[:k]))
            if f:
                rest = parts[k:]
                eid = self._top_level(f, rest[0]) if len(rest) == 1 else cat.qn_index.get((f, ".".join(rest)))
                if eid:
                    return eid, "module_attr", "high"
        if receiver_type and (cls := self._find_class(file, receiver_type)):
            eid = self._method_in_hierarchy(cls, last)
            return (eid, "receiver_type", "high") if eid else None
        if len(parts) == 2:
            class_id = (self._top_level(file, head, ("class",)) or
                        (al.symbols.get(head) if head in al.symbols and cat.entities[al.symbols[head]].type == "class" else None))
            if class_id and (eid := self._method_in_hierarchy(class_id, last)):
                return eid, "class_attr", "high"
        if last not in GENERIC_NAMES:
            eid = self._unique(last, kinds=("method", "function"), files=imported)
            if eid:
                return eid, "imported_file", "medium"
            eid = self._unique(last, kinds=("method", "function"))
            if eid:
                return eid, "unique_name", "low"
        return None
