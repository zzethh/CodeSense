from __future__ import annotations

from ..parsing.models import Chunk, ParsedFile
from .entities import Catalog
from .models import DocChunk


def _owner(cat: Catalog, pf: ParsedFile, c: Chunk) -> str:
    candidates = []
    if c.meta.get("symbol"):
        candidates.append((pf.path, c.meta["symbol"]))
    if c.kind in ("api_endpoint", "api_schema", "test_failure", "sql_table"):
        candidates.append((pf.path, c.title))
    if c.kind == "sql_statement" and " " in c.title:
        candidates.append((pf.path, c.title.split(" ", 1)[1]))
    for key in candidates:
        if key in cat.qn_index:
            return cat.qn_index[key]
    if c.kind == "log_error" and f"log_event:{pf.path}:{c.start_line}" in cat.entities:
        return f"log_event:{pf.path}:{c.start_line}"
    return cat.files[pf.path]


def build_chunks(cat: Catalog, parsed: list[ParsedFile]) -> list[DocChunk]:
    out: list[DocChunk] = []
    for pf in parsed:
        lang = cat.language(pf.path)
        for c in pf.chunks:
            text, meta = c.text, c.meta
            if (uses := cat.image_context.get(pf.path)) and c.kind == "image":
                uses = uses[:10]
                text += " " + " ".join(
                    f"Referenced in {u['file']}:{u['line']}" + (f" under '{u['heading']}'" if u["heading"] else "")
                    + (f" with caption/alt '{u['alt']}'" if u["alt"] else "") + "." for u in uses)
                meta = {**c.meta, "referenced_by": uses}
            owner_id = _owner(cat, pf, c)
            owner = cat.entities[owner_id]
            header = pf.path + (f" [{lang}]" if lang else "")
            if owner.type != "file":
                header += f" | {owner.type} {owner.qualified_name}"
            elif c.title and c.title != pf.path:
                header += f" | {c.title}"
            if c.page:
                header += f" | page {c.page}"
            out.append(DocChunk(id=c.id, entity_id=owner_id, file=pf.path, kind=c.kind, title=c.title, text=text,
                                search_text=f"{header}\n{text}", category=pf.category.value, language=lang,
                                start_line=c.start_line, end_line=c.end_line, page=c.page, meta=meta))
    return out
