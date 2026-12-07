from __future__ import annotations

import fnmatch
import re
import time
from typing import Callable, Optional

from ..index import Filters, KnowledgeBase
from ..normalize.models import DocChunk, Rel
from .retrieval import Evidence, graph_fact_chunk
from .tracing import Tracer


def _ev(chunk: DocChunk, source: str, score: float = 0.0) -> Evidence:
    return Evidence(chunk=chunk, score=score, sources={source})


class Toolbox:
    def __init__(self, kb: KnowledgeBase, tracer: Tracer):
        self.kb, self.tracer = kb, tracer

    def _run(self, name: str, args: dict, fn: Callable[[], list[Evidence]]) -> list[Evidence]:
        t = time.perf_counter()
        out = fn()
        self.tracer.tool(name, args, len(out), (time.perf_counter() - t) * 1000)
        return out

    def search_keyword(self, query: str, k: int = 20, filters: Optional[Filters] = None) -> list[Evidence]:
        return self._run("search_keyword", {"query": query, "k": k, "filters": _fdesc(filters)},
                         lambda: [_ev(h.chunk, "bm25", h.score) for h in self.kb.search_keyword(query, k, filters)])

    def search_vector(self, query: str, k: int = 20, filters: Optional[Filters] = None) -> list[Evidence]:
        if self.kb.vector is None:
            return []
        return self._run("search_vector", {"query": query, "k": k, "filters": _fdesc(filters)},
                         lambda: [_ev(h.chunk, "vector", h.score) for h in self.kb.search_vector(query, k, filters)])

    def entity_lookup(self, names: list[str]) -> tuple[list[Evidence], list[str]]:
        ids: list[str] = []

        def go() -> list[Evidence]:
            out: list[Evidence] = []
            for n in names:
                for e in self.kb.graph.find(n, types=["function", "method", "class", "table", "endpoint", "schema", "file"], limit=3):
                    if e.id not in ids:
                        ids.append(e.id)
                        out += [_ev(c, "entity", 1.0) for c in self.kb.chunks_for_entity(e.id)[:2]]
            return out
        return self._run("entity_lookup", {"names": names}, go), ids

    def graph_expand(self, anchors: list[str], mode: str, depth: int = 1, limit: int = 8) -> tuple[list[Evidence], set[str]]:
        g, kb = self.kb.graph, self.kb
        reached: set[str] = set()

        def go() -> list[Evidence]:
            out: list[Evidence] = []
            for a in anchors[:3]:
                if mode == "impact":
                    hits = g.impact(a, depth=depth, min_confidence="medium")
                elif mode == "callers":
                    hits = g.callers(a, depth, "medium")
                elif mode == "callees":
                    hits = g.callees(a, depth, "medium")
                else:
                    hits = [{"id": o, "depth": 1, "via": {"from": a, "rel": r, "confidence": m.get("confidence")}}
                            for o, r, m in g.neighbors(a, [Rel.CALLS, Rel.INHERITS, Rel.IMPORTS, Rel.MAPS_TO,
                                                           Rel.IMPLEMENTS, Rel.USES_SCHEMA, Rel.FOREIGN_KEY], "both", "medium")]
                hits = [h for h in hits if kb.entities[h["id"]].type not in ("directory", "external_module")][:limit]
                if not hits:
                    continue
                ae = kb.entities[a]
                lines = []
                for h in hits:
                    e = kb.entities[h["id"]]
                    reached.add(e.id)
                    rel = h["via"]
                    lines.append(f"- depth {h['depth']}: {e.type} {e.qualified_name} ({e.file}:{e.start_line}-{e.end_line}) "
                                 f"via {rel['rel']} from {kb.entities[rel['from']].qualified_name} [{rel.get('confidence')}]")
                    out += [_ev(c, "graph", 0.5) for c in kb.chunks_for_entity(e.id)[:1]]
                if ae.file:
                    title = f"{mode} of {ae.qualified_name}"
                    out.append(_ev(graph_fact_chunk(kb, title, [f"{title}:"] + lines, ae.file, ae.start_line, ae.end_line,
                                                    a, f"{mode}:{a}"), "graph", 0.9))
            return out
        return self._run("graph_expand", {"anchors": anchors[:3], "mode": mode, "depth": depth}, go), reached

    def image_search(self, query: str, k: int = 3) -> list[Evidence]:
        kb = self.kb

        def go() -> list[Evidence]:
            out: list[Evidence] = []
            for h in kb.search_keyword(query, k, Filters(categories={"image"})):
                img = _ev(h.chunk, "image_search", h.score)
                out.append(img)
                ent = h.chunk.entity_id
                for doc, rel, meta in kb.graph.neighbors(ent, [Rel.REFERENCES_IMAGE], "in"):
                    heading = meta.get("heading", "")
                    docfile = kb.entities[doc].file
                    for c in _chunks_of_file(kb, doc):
                        if c.kind == "doc_section" and c.title == heading:
                            out.append(_ev(c, "image_search", h.score * 0.8))
                    for dst, _, m in kb.graph.neighbors(doc, [Rel.MENTIONS], "out", "medium"):
                        if m.get("title") == heading:
                            out += [_ev(c, "image_search", h.score * 0.6) for c in kb.chunks_for_entity(dst)[:1]]
                for dst, _, m in kb.graph.neighbors(ent, [Rel.DEPICTS], "out"):
                    out += [_ev(c, "image_search", h.score * 0.7) for c in kb.chunks_for_entity(dst)[:1]]
            return out
        return self._run("image_search", {"query": query, "k": k}, go)

    def log_analysis(self, query: str, k: int = 6) -> list[Evidence]:
        kb = self.kb

        def go() -> list[Evidence]:
            out: list[Evidence] = []
            hits = kb.search_keyword(query, k, Filters(kinds={"log_error", "test_failure", "log_summary"}))
            for h in hits:
                out.append(_ev(h.chunk, "log_analysis", h.score))
                for dst, _, m in kb.graph.neighbors(h.chunk.entity_id, [Rel.FAILS_AT], "out"):
                    out += [_ev(c, "log_analysis", h.score * 0.8) for c in kb.chunks_for_entity(dst)[:1]]
            return out
        return self._run("log_analysis", {"query": query, "k": k}, go)

    def test_inspect(self, entity_id: str, limit: int = 6) -> list[Evidence]:
        kb = self.kb

        def go() -> list[Evidence]:
            e, out, seen = kb.entities[entity_id], [], set()
            for h in kb.graph.callers(entity_id, 1, "low"):
                he = kb.entities[h["id"]]
                if he.meta.get("is_test") and he.id not in seen:
                    seen.add(he.id)
                    out += [_ev(c, "test_inspect", 0.9) for c in kb.chunks_for_entity(he.id)[:1]]
            for h in kb.search_keyword(e.name, 10, Filters(categories={"source_code"}, kinds={"function", "method", "class"})):
                if kb.entities[f"file:{h.chunk.file}"].meta.get("is_test") and h.chunk.entity_id not in seen:
                    seen.add(h.chunk.entity_id)
                    out.append(_ev(h.chunk, "test_inspect", h.score))
            return out[:limit]
        return self._run("test_inspect", {"entity": entity_id}, go)

    def security_scan(self, scope: Optional[str] = None, entity_ids: Optional[list[str]] = None, limit: int = 25,
                      include_tests: bool = False) -> tuple[list[Evidence], list[dict]]:
        kb = self.kb
        findings: list[dict] = []

        def go() -> list[Evidence]:
            files = _scan_files(kb, scope, entity_ids, include_tests)
            for path in files:
                findings.extend(scan_file(kb, path))
            findings.sort(key=lambda f: (-_SEV_RANK[f["severity"]], f["file"], f["line"]))
            seen_rule: dict[str, int] = {}
            picked = []
            for f in findings:
                if seen_rule.get(f["rule"], 0) < 6:
                    seen_rule[f["rule"]] = seen_rule.get(f["rule"], 0) + 1
                    picked.append(f)
            findings[:] = picked[:limit]
            out = []
            for f in findings:
                text = f["context"]
                ch = DocChunk(id=f"sec::{f['file']}:{f['line']}:{f['rule']}", entity_id=f"file:{f['file']}", file=f["file"],
                              kind="security_finding", title=f"{f['rule']} ({f['severity']})", text=text,
                              search_text=f"{f['file']} | {f['rule']}\n{text}", category="security",
                              start_line=f["start"], end_line=f["end"], meta={"rule": f["rule"], "severity": f["severity"]})
                out.append(_ev(ch, "security_scan", 1.0))
            return out
        ev = self._run("security_scan", {"scope": scope, "entities": entity_ids}, go)
        return ev, findings


def _chunks_of_file(kb: KnowledgeBase, file_entity_id: str) -> list[DocChunk]:
    return kb.chunks_for_entity(file_entity_id)


def _fdesc(f: Optional[Filters]) -> dict:
    if f is None:
        return {}
    return {k: (sorted(v) if isinstance(v, set) else v) for k, v in vars(f).items() if v not in (None, True)}


_SEV_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3}
_RULES: list[tuple[str, str, str, re.Pattern, tuple[str, ...]]] = [
    ("code-eval", "high", "eval() on dynamic input can execute arbitrary code.", re.compile(r"(?<![\w.])eval\("), ("python", "javascript", "typescript", "php")),
    ("code-exec", "high", "exec() runs arbitrary code.", re.compile(r"(?<![\w.])exec\((?!ute)"), ("python",)),
    ("unsafe-deserialization", "high", "pickle/marshal/yaml.load can execute code while loading untrusted data.", re.compile(r"\b(?:pickle|cPickle|marshal)\.loads?\(|\byaml\.load\((?![^)]*Loader=(?:yaml\.)?SafeLoader)"), ("python",)),
    ("shell-injection", "high", "subprocess with shell=True / os.system builds a shell command and risks command injection.", re.compile(r"shell\s*=\s*True|\bos\.(?:system|popen)\("), ("python",)),
    ("sql-string-building", "high", "SQL assembled with string formatting risks SQL injection; use parameters.", re.compile(r"""(?:\.raw|\.extra|execute|executemany)\(\s*(?:f["']|["'][^"']*["']\s*(?:%|\.format\())"""), ("python",)),
    ("tls-verification-disabled", "medium", "verify=False disables certificate validation.", re.compile(r"verify\s*=\s*False"), ("python",)),
    ("weak-hash", "medium", "MD5/SHA1 are weak for security purposes (passwords, signatures).", re.compile(r"hashlib\.(?:md5|sha1)\("), ("python",)),
    ("csrf-exempt", "medium", "csrf_exempt disables CSRF protection for the view.", re.compile(r"@csrf_exempt|csrf_exempt\("), ("python",)),
    ("mark-safe", "medium", "mark_safe/|safe bypasses HTML auto-escaping (XSS risk).", re.compile(r"\bmark_safe\(|\|\s*safe\b"), ("python",)),
    ("debug-enabled", "medium", "DEBUG = True must not reach production.", re.compile(r"^\s*DEBUG\s*=\s*True\b", re.M), ("python",)),
    ("allowed-hosts-wildcard", "medium", "ALLOWED_HOSTS wildcard accepts any Host header.", re.compile(r"ALLOWED_HOSTS\s*=\s*\[\s*['\"]\*['\"]"), ("python",)),
    ("insecure-temp-file", "low", "tempfile.mktemp is race-prone.", re.compile(r"tempfile\.mktemp\("), ("python",)),
    ("hardcoded-secret", "high", "A credential-looking literal is assigned in source.", re.compile(r"""(?i)\b(?:password|passwd|secret(?:_key)?|api[_-]?key|auth[_-]?token|access[_-]?key)\w*\s*=\s*['"][^'"\s]{8,}['"]"""), ("python", "javascript", "typescript", "php")),
    ("dom-xss", "medium", "Writing HTML from variables (innerHTML / dangerouslySetInnerHTML / document.write) risks XSS.", re.compile(r"dangerouslySetInnerHTML|\.innerHTML\s*=|document\.write\("), ("javascript", "typescript")),
    ("dynamic-function", "medium", "new Function(...) evaluates a string as code.", re.compile(r"new\s+Function\("), ("javascript", "typescript")),
]
_PLACEHOLDER_VALUE = re.compile(r"""['"](?:x{4,}|\*+|changeme|change[-_ ]me|your[-_].*|<.*>|\$\{.*\}|example.*|test.*|dummy.*|password|secret)['"]""", re.I)


def _scan_files(kb: KnowledgeBase, scope: Optional[str], entity_ids: Optional[list[str]], include_tests: bool) -> list[str]:
    files: list[str] = []
    if entity_ids:
        files = [kb.entities[i].file for i in entity_ids if kb.entities[i].file]
    for fe in kb.entities.values():
        if fe.type != "file" or fe.meta.get("category") != "source_code":
            continue
        if entity_ids:
            continue
        if scope and not (fnmatch.fnmatch(fe.file, scope) or fe.file.startswith(scope.rstrip("*"))):
            continue
        files.append(fe.file)
    return [f for f in dict.fromkeys(files) if include_tests or not kb.entities[f"file:{f}"].meta.get("is_test")]


def scan_file(kb: KnowledgeBase, path: str, context: int = 2) -> list[dict]:
    fe = kb.entities[f"file:{path}"]
    lang = fe.meta.get("language")
    try:
        lines = (kb.source_dir / path).read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError:
        return []
    out = []
    text = "\n".join(lines)
    for rule, sev, why, rx, langs in _RULES:
        if lang not in langs:
            continue
        for m in rx.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            src_line = lines[line - 1]
            if src_line.lstrip().startswith(("#", "//", "*")) or _PLACEHOLDER_VALUE.search(src_line) and rule == "hardcoded-secret":
                continue
            if rule == "hardcoded-secret" and re.search(r"(?:env|environ|getenv|settings|config)\b", src_line, re.I):
                continue
            s, e = max(1, line - context), min(len(lines), line + context)
            out.append({"rule": rule, "severity": sev, "why": why, "file": path, "line": line, "start": s, "end": e,
                        "context": "\n".join(lines[s - 1:e])})
    return out
