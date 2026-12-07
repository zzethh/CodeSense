from __future__ import annotations

import posixpath
import sys
from dataclasses import dataclass, field
from typing import Optional

from ..parsing.models import Ref
from .entities import PathIndex

_JS_EXTS = ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".json")
_JS_INDEX = ("/index.ts", "/index.tsx", "/index.js", "/index.jsx", "/index.mjs")
_STDLIB = getattr(sys, "stdlib_module_names", frozenset())
_FAMILY = {"python": "python", "javascript": "js", "typescript": "js", "java": "java", "kotlin": "java",
           "csharp": "csharp", "go": "go", "php": "php", "rust": "rust", "c": "c", "cpp": "c", "ruby": "ruby",
           "shell": "shell", "swift": "swift"}


@dataclass
class ImportResolution:
    module_file: Optional[str] = None
    files: list[str] = field(default_factory=list)
    submodules: dict[str, str] = field(default_factory=dict)
    external: Optional[str] = None
    via: str = ""
    ambiguous: bool = False


def _join(src: str, rel: str) -> str:
    return posixpath.normpath(posixpath.join(posixpath.dirname(src), rel))


def _dir_files(idx: PathIndex, tail: str, exts: tuple[str, ...], cap: int = 20) -> list[str]:
    dirs: dict[str, list[str]] = {}
    for p in idx.paths:
        if p.endswith(exts) and (posixpath.dirname(p) == tail or posixpath.dirname(p).endswith("/" + tail)):
            dirs.setdefault(posixpath.dirname(p), []).append(p)
    if len(dirs) != 1:
        return []
    return sorted(next(iter(dirs.values())))[:cap]


def _python(ref: Ref, src: str, idx: PathIndex) -> ImportResolution:
    t = ref.target
    names = ref.meta.get("names") or []
    res = ImportResolution()
    base = t.replace(".", "/")
    variants = [f"{base}.py", f"{base}/__init__.py"] if t else []
    if ref.meta.get("relative"):
        found = idx.exact(variants)
        if found:
            res.module_file, res.via = found, "relative"
    else:
        top = t.split(".")[0]
        if top in _STDLIB:
            res.module_file = idx.exact(variants)
            res.via = "root" if res.module_file else ""
        else:
            res.module_file, res.ambiguous = idx.suffix(variants, near=src)
            res.via = "suffix" if res.module_file else ""
    if res.module_file:
        res.files.append(res.module_file)
    for n in names:
        sub = [f"{base}/{n}.py", f"{base}/{n}/__init__.py"] if t else [f"{n}.py", f"{n}/__init__.py"]
        found = idx.exact(sub) if (ref.meta.get("relative") or not t) else idx.suffix(sub, near=src)[0]
        if found:
            res.submodules[n] = found
            res.files.append(found)
    if not res.files and not ref.meta.get("relative") and t:
        res.external = t.split(".")[0]
    return res


def _js(ref: Ref, src: str, idx: PathIndex) -> ImportResolution:
    spec = ref.target
    res = ImportResolution()

    def candidates(p: str) -> list[str]:
        stems = [p]
        for e in (".js", ".jsx", ".mjs", ".cjs"):
            if p.endswith(e):
                stems.append(p[: -len(e)])
        return [s + e for s in stems for e in _JS_EXTS] + [s + i for s in stems for i in _JS_INDEX]

    if spec.startswith("."):
        res.module_file = idx.exact(candidates(_join(src, spec)))
        res.via = "relative"
    elif spec.startswith(("@/", "~/", "src/")):
        tail = spec.split("/", 1)[1] if spec[0] in "@~" else spec
        res.module_file, res.ambiguous = idx.suffix(candidates(tail), near=src)
        res.via = "alias"
    if res.module_file:
        res.files.append(res.module_file)
    elif not spec.startswith((".", "@/", "~/", "src/")):
        parts = spec.split("/")
        res.external = "/".join(parts[:2]) if spec.startswith("@") else parts[0]
    return res


def _java(ref: Ref, src: str, idx: PathIndex) -> ImportResolution:
    spec = ref.target.rstrip(".")
    exts = (".java", ".kt")
    res = ImportResolution()
    parts = spec.split(".")
    for k in range(len(parts), 0, -1):
        found, amb = idx.suffix(["/".join(parts[:k]) + e for e in exts], near=src)
        if found:
            res.module_file, res.ambiguous, res.via = found, amb, "fqcn"
            res.files.append(found)
            return res
    if (files := _dir_files(idx, "/".join(parts), exts)):
        res.files, res.via = files, "package"
        return res
    res.external = ".".join(parts[:2])
    return res


def _csharp(ref: Ref, src: str, idx: PathIndex) -> ImportResolution:
    parts = ref.target.rstrip(".").split(".")
    files = _dir_files(idx, "/".join(parts), (".cs",))
    return ImportResolution(files=files, via="namespace_dir") if files else ImportResolution(external=".".join(parts[:2]))


def _go(ref: Ref, src: str, idx: PathIndex) -> ImportResolution:
    parts = ref.target.split("/")
    if "." in parts[0]:
        for k in range(len(parts)):
            files = _dir_files(idx, "/".join(parts[k:]), (".go",), cap=30)
            if files:
                return ImportResolution(files=files, via="package_dir")
    return ImportResolution(external=ref.target)


def _php(ref: Ref, src: str, idx: PathIndex) -> ImportResolution:
    spec = ref.target
    if "\\" in spec:
        found, amb = idx.suffix([spec.strip("\\").replace("\\", "/") + ".php"], near=src)
        if found:
            return ImportResolution(module_file=found, files=[found], via="namespace", ambiguous=amb)
        return ImportResolution(external=spec.split("\\")[0])
    found = idx.exact([_join(src, spec)]) or idx.suffix([spec.lstrip("./")], near=src)[0]
    return ImportResolution(module_file=found, files=[found], via="path") if found else ImportResolution()


def _rust(ref: Ref, src: str, idx: PathIndex) -> ImportResolution:
    spec = ref.target
    if "::" not in spec and ref.target.isidentifier() and not spec[0].isupper():
        found = idx.exact([_join(src, spec + ".rs"), _join(src, spec + "/mod.rs")])
        return ImportResolution(module_file=found, files=[found], via="mod") if found else ImportResolution()
    parts = [p for p in spec.split("::") if p not in ("crate", "self", "super", "")]
    if spec.split("::")[0] in ("std", "core", "alloc"):
        return ImportResolution(external=spec.split("::")[0])
    for k in range(len(parts), 0, -1):
        tail = "/".join(parts[:k])
        found, amb = idx.suffix([tail + ".rs", tail + "/mod.rs"], near=src)
        if found:
            return ImportResolution(module_file=found, files=[found], via="path", ambiguous=amb)
    return ImportResolution(external=spec.split("::")[0]) if spec.split("::")[0] not in ("crate", "self", "super") else ImportResolution()


def _c(ref: Ref, src: str, idx: PathIndex) -> ImportResolution:
    found = idx.exact([_join(src, ref.target)])
    amb = False
    if not found:
        found, amb = idx.suffix([ref.target], near=src)
    return ImportResolution(module_file=found, files=[found], via="include", ambiguous=amb) if found \
        else ImportResolution(external=ref.target)


def _ruby(ref: Ref, src: str, idx: PathIndex) -> ImportResolution:
    t = ref.target if ref.target.endswith(".rb") else ref.target + ".rb"
    found = idx.exact([_join(src, t)]) or idx.suffix([t], near=src)[0]
    return ImportResolution(module_file=found, files=[found], via="require") if found \
        else ImportResolution(external=ref.target.split("/")[0])


def _shell(ref: Ref, src: str, idx: PathIndex) -> ImportResolution:
    found = idx.exact([_join(src, ref.target)])
    return ImportResolution(module_file=found, files=[found], via="source") if found else ImportResolution()


def _swift(ref: Ref, src: str, idx: PathIndex) -> ImportResolution:
    return ImportResolution(external=ref.target)


_RESOLVERS = {"python": _python, "js": _js, "java": _java, "csharp": _csharp, "go": _go, "php": _php, "rust": _rust,
              "c": _c, "ruby": _ruby, "shell": _shell, "swift": _swift}


def resolve_import(ref: Ref, src: str, language: Optional[str], idx: PathIndex) -> ImportResolution:
    fn = _RESOLVERS.get(_FAMILY.get(language or "", ""))
    return fn(ref, src, idx) if fn else ImportResolution()
