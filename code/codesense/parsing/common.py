from __future__ import annotations

import posixpath
import re
from pathlib import Path
from typing import Iterator, Optional
from urllib.parse import unquote

from ..repository.models import Category
from .models import Chunk, ParsedFile

MAX_CHUNK_CHARS = 3000
_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def read_text(path: Path) -> str:
    return Path(path).read_bytes().decode("utf-8", errors="replace")


def split_lines(text: str) -> list[str]:
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [ln[:-1] if ln.endswith("\r") else ln for ln in lines]


def line_windows(lines: list[str], start: int, end: int, max_chars: int = MAX_CHUNK_CHARS) -> Iterator[tuple[int, int]]:
    s, size = start, 0
    for i in range(start, end + 1):
        n = len(lines[i - 1]) + 1
        if size and size + n > max_chars:
            yield s, i - 1
            s, size = i, 0
        size += n
    if s <= end:
        yield s, end


def slice_text(lines: list[str], start: int, end: int, max_chars: int = MAX_CHUNK_CHARS) -> str:
    return "\n".join(lines[start - 1:end])[: max_chars * 2]


def add_range_chunks(pf: ParsedFile, lines: list[str], start: int, end: int, kind: str, title: str = "",
                     **meta) -> None:
    pieces = list(line_windows(lines, start, end))
    for n, (s, e) in enumerate(pieces, 1):
        m = dict(meta)
        if len(pieces) > 1:
            m["part"] = f"{n}/{len(pieces)}"
        pf.chunks.append(Chunk(pf.path, kind, slice_text(lines, s, e), s, e, title=title, meta=m))


def merge_ranges(ranges: list[tuple[int, int]], gap: int = 1) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for s, e in sorted(ranges):
        if out and s <= out[-1][1] + gap + 1:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def resolve_repo_path(from_file: str, target: str) -> Optional[str]:
    t = target.strip().split("#")[0].split("?")[0]
    if not t or _SCHEME_RE.match(t) or t.startswith("//"):
        return None
    t = unquote(t)
    base = "" if t.startswith("/") else posixpath.dirname(from_file)
    p = posixpath.normpath(posixpath.join(base, t.lstrip("/")))
    return None if p.startswith("..") or p == "." else p


def parse_plain(rel: str, text: str, category: Category, kind: str = "text", parser: str = "text_windows",
                error: Optional[str] = None) -> ParsedFile:
    lines = split_lines(text)
    pf = ParsedFile(rel, category, parser, error=error)
    if lines:
        add_range_chunks(pf, lines, 1, len(lines), kind, title=rel)
    return pf
