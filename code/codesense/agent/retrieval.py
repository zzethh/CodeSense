from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

from ..index import KnowledgeBase
from ..index.bm25 import tokenize
from ..normalize.models import DocChunk
from .guardrails import neutralize, range_is_valid, redact_secrets

RRF_K = 60
_QUESTION_WORDS = frozenset("""what how does do did is are was were which where when why who whom can could should would
will the of in on for to and or an a it its this that these those there their with without from by as at be been work
works working use used uses using explain describe tell show give me about please repository repo code codebase
project application app implemented implement implementation""".split())
_CODE_KINDS = {"function", "method", "class", "module_code"}
_DOC_KINDS = {"doc_section", "text", "pdf_page", "config"}


@dataclass
class Evidence:
    chunk: DocChunk
    score: float = 0.0
    sources: set[str] = field(default_factory=set)
    features: dict = field(default_factory=dict)
    flagged: list[str] = field(default_factory=list)
    text: str = ""
    citation_id: int = 0


def content_tokens(query: str) -> list[str]:
    return [t for t in dict.fromkeys(tokenize(query)) if t not in _QUESTION_WORDS and len(t) > 2]


def rrf(rankings: dict[str, list[str]], weights: Optional[dict[str, float]] = None) -> dict[str, float]:
    out: dict[str, float] = {}
    for src, ids in rankings.items():
        w = (weights or {}).get(src, 1.0)
        for rank, cid in enumerate(ids, 1):
            out[cid] = out.get(cid, 0.0) + w / (RRF_K + rank)
    return out


def idf_weights(kb: KnowledgeBase, tokens: Iterable[str]) -> dict[str, float]:
    n = len(kb.bm25.ids)
    out = {}
    for t in tokens:
        df = len(kb.bm25.postings.get(t, ()))
        out[t] = math.log(1 + n / (df + 0.5)) if df else math.log(1 + n / 0.5)
    return out


def coverage(kb: KnowledgeBase, query: str, evidence: list[Evidence], top: int = 5) -> float:
    toks = content_tokens(query)
    if not toks:
        return 1.0
    w = idf_weights(kb, toks)
    seen: set[str] = set()
    for ev in evidence[:top]:
        seen |= set(tokenize(ev.chunk.search_text + " " + ev.chunk.title))
    return sum(w[t] for t in toks if t in seen) / sum(w.values())


def rerank(kb: KnowledgeBase, query: str, candidates: dict[str, Evidence], intent: str,
           anchor_entities: set[str], near_entities: set[str], tests_wanted: bool = False) -> list[Evidence]:
    toks = content_tokens(query)
    w = idf_weights(kb, toks)
    total_w = sum(w.values()) or 1.0
    max_rrf = max((e.score for e in candidates.values()), default=1.0) or 1.0
    for ev in candidates.values():
        c = ev.chunk
        head = set(tokenize(c.title + " " + (kb.entities[c.entity_id].qualified_name if c.entity_id in kb.entities else "")))
        body = set(tokenize(c.search_text))
        lex = sum(w[t] for t in toks if t in body) / total_w
        name_hit = sum(w[t] for t in toks if t in head) / total_w
        f = {"fusion": ev.score / max_rrf, "lexical": lex, "name": name_hit}
        f["anchor"] = 1.0 if c.entity_id in anchor_entities else 0.0
        f["near"] = 1.0 if c.entity_id in near_entities else 0.0
        f["agree"] = min(1.0, (len(ev.sources) - 1) / 2)
        prior = 0.0
        if intent in ("code_explain", "flow_trace", "dependency_lookup", "impact_analysis") and c.kind in _CODE_KINDS:
            prior = 0.12
        elif intent in ("docs_question", "multimodal") and (c.kind in _DOC_KINDS or c.category == "image"):
            prior = 0.12
        elif intent == "log_investigation" and c.kind in ("log_error", "test_failure", "log_summary"):
            prior = 0.15
        elif intent == "security" and c.kind in ("security_finding",):
            prior = 0.2
        f["prior"] = prior
        is_test = bool(kb.entities.get(f"file:{c.file}") and kb.entities[f"file:{c.file}"].meta.get("is_test"))
        f["test_penalty"] = -0.12 if (is_test and not tests_wanted) else 0.0
        f["class_header"] = -0.05 if c.kind == "module_code" else 0.0
        ev.features = f
        ev.score = (0.30 * f["fusion"] + 0.30 * f["lexical"] + 0.20 * f["name"] + 0.25 * f["anchor"] + 0.08 * f["near"]
                    + 0.08 * f["agree"] + prior + f["test_penalty"] + f["class_header"])
    return sorted(candidates.values(), key=lambda e: -e.score)


def graph_fact_chunk(kb: KnowledgeBase, title: str, lines: list[str], file: str, start: Optional[int],
                     end: Optional[int], entity_id: str, ident: str) -> DocChunk:
    text = "\n".join(lines)
    return DocChunk(id=f"graph::{ident}", entity_id=entity_id, file=file, kind="graph_fact", title=title, text=text,
                    search_text=f"{file} | {title}\n{text}", category="graph", start_line=start, end_line=end)


def _overlaps(a: DocChunk, b: DocChunk) -> bool:
    if a.file != b.file or a.start_line is None or b.start_line is None:
        return False
    return a.start_line <= (b.end_line or b.start_line) and b.start_line <= (a.end_line or a.start_line)


def prepare(ev: Evidence, per_item_chars: int = 1800) -> Evidence:
    text, ev.flagged = neutralize(ev.chunk.text[:per_item_chars])
    ev.text, _ = redact_secrets(text)
    return ev


def number(items: list[Evidence], per_item_chars: int = 1800) -> list[Evidence]:
    for i, ev in enumerate(items, 1):
        prepare(ev, per_item_chars).citation_id = i
    return items


def to_citation(ev: Evidence) -> dict:
    c = ev.chunk
    return {"id": ev.citation_id, "file": c.file, "kind": c.kind, "title": c.title, "start_line": c.start_line,
            "end_line": c.end_line, "page": c.page, "snippet": ev.text[:700], "score": round(ev.score, 3),
            "sources": sorted(ev.sources), "entity_id": c.entity_id, "is_image": c.category == "image"}


def assemble_context(kb: KnowledgeBase, ranked: list[Evidence], max_items: int, budget_chars: int = 14000,
                     per_item_chars: int = 1800, reserve: Optional[list[Evidence]] = None) -> list[Evidence]:
    picked: list[Evidence] = []
    used = 0
    for ev in ranked:
        c = ev.chunk
        if any(p.chunk.id == c.id for p in picked):
            continue
        if c.kind != "graph_fact" and any(_overlaps(c, p.chunk) and p.chunk.kind != "graph_fact" for p in picked):
            continue
        if not range_is_valid(kb.entities, c.file, c.start_line, c.end_line, c.page) and c.kind != "graph_fact":
            continue
        prepare(ev, per_item_chars)
        if used + len(ev.text) > budget_chars and picked:
            break
        used += len(ev.text)
        picked.append(ev)
        if len(picked) >= max_items:
            break
    keep = {r.chunk.id for r in reserve or []}
    for r in reserve or []:
        if all(p.chunk.id != r.chunk.id for p in picked):
            if len(picked) >= max_items:
                drop = next((i for i in range(len(picked) - 1, -1, -1) if picked[i].chunk.id not in keep), None)
                if drop is None:
                    break
                picked.pop(drop)
            picked.append(prepare(r, per_item_chars))
    for i, ev in enumerate(picked, 1):
        ev.citation_id = i
    return picked


_SENT = re.compile(r"(?<=[.!?])\s+")


def first_sentences(text: str, n: int = 2, limit: int = 260) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return " ".join(_SENT.split(text)[:n])[:limit]
