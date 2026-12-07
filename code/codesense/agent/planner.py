from __future__ import annotations

import json
import re
from typing import Optional
from dataclasses import dataclass, field

from ..index import Filters, KnowledgeBase
from .retrieval import content_tokens

INTENTS = ("code_explain", "flow_trace", "dependency_lookup", "impact_analysis", "security", "log_investigation",
           "multimodal", "docs_question", "general")
_RULES: list[tuple[str, re.Pattern]] = [
    ("log_investigation", re.compile(r"traceback|stack\s*trace|\blogs?\b|log file|error message|exception|root cause|failed with|crash", re.I)),
    ("security", re.compile(r"secur|vulnerab|unsafe|injection|\bxss\b|csrf|secret|credential|hardcoded|insecure|exploit|sanitiz|permission check", re.I)),
    ("multimodal", re.compile(r"diagram|screenshot|image|figure|picture|\bui\b|erd\b|er diagram|architecture (?:chart|picture)|shown in|looks like|visual", re.I)),
    ("impact_analysis", re.compile(r"impact|affect|break|ripple|if (?:i|we) (?:change|modify|rename|remove|delete)|depend(?:s|ent|ency|encies)? on|blast radius", re.I)),
    ("dependency_lookup", re.compile(r"who calls|callers?|called by|where (?:is|are) .* (?:used|called|defined)|usages?|used by|imports?", re.I)),
    ("flow_trace", re.compile(r"flow|lifecycle|step by step|what happens when|sequence|end[- ]to[- ]end|trace the|call chain|pipeline|how (?:is|are|does|do) .*(?:created|processed|handled|work)", re.I)),
    ("docs_question", re.compile(r"documentation|docs?\b|guide|tutorial|according to|how (?:to|do i|can i)|configure|setting|install|what is", re.I)),
    ("code_explain", re.compile(r"function|class|method|module|implement|model|serializer|view|endpoint|api\b|define|explain|purpose", re.I)),
]
_BACKTICK = re.compile(r"`([^`\n]{2,100})`")
_PATH = re.compile(r"(?:[\w.\-]+/)+[\w.\-]+\.\w{1,6}")
_DOTTED = re.compile(r"\b[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+\b")
_CAMEL = re.compile(r"\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+\b")
_SNAKE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
_FILE_EXT = re.compile(r"\.(?:py|js|ts|tsx|md|png|svg|yaml|yml|json|sql|log|xml|toml)$")


@dataclass
class Step:
    tool: str
    args: dict = field(default_factory=dict)


@dataclass
class Understanding:
    intent: str
    entity_names: list[str]
    entity_ids: list[str]
    steps: list[Step]
    filters: dict
    search_queries: list[str]
    llm_keywords: str = ""


def classify_intent(question: str) -> str:
    for intent, rx in _RULES:
        if rx.search(question):
            return intent
    return "general"


def extract_names(question: str) -> list[str]:
    names: list[str] = _BACKTICK.findall(question) + _PATH.findall(question) + _DOTTED.findall(question)
    names += _CAMEL.findall(question) + _SNAKE.findall(question)
    return [n.strip().rstrip("().,;:") for n in dict.fromkeys(names) if n.strip()]


def resolve_names(kb: KnowledgeBase, names: list[str], limit: int = 5) -> tuple[list[str], list[str]]:
    kept, ids = [], []
    for n in names:
        for e in kb.graph.find(n, limit=4):
            if e.type in ("directory", "external_module"):
                continue
            if n.lower() in (e.name.lower(), e.qualified_name.lower()) or (e.file and e.file.lower().endswith(n.lower())):
                if e.id not in ids:
                    ids.append(e.id)
                    if n not in kept:
                        kept.append(n)
                break
        if len(ids) >= limit:
            break
    ids.sort(key=lambda i: kb.entities[i].type == "file")
    return kept, ids


def expand_identifiers(question: str) -> str:
    toks = [t for t in re.findall(r"[A-Za-z0-9]+", question.lower()) if len(t) > 2]
    toks = [t for t in toks if t in content_tokens(" ".join(toks))]
    return " ".join(a + b for a, b in zip(toks, toks[1:]))


def docs_filter() -> Filters:
    return Filters(categories={"doc_config", "pdf"})


def plan_steps(intent: str, has_entities: bool, vector: bool) -> list[Step]:
    s = [Step("search_keyword"), Step("search_keyword", {"expanded": True})]
    if vector:
        s.append(Step("search_vector"))
    if has_entities:
        s.insert(0, Step("entity_lookup"))
    if intent in ("code_explain",):
        s.append(Step("graph_expand", {"mode": "neighbors", "depth": 1}))
    elif intent == "flow_trace":
        s += [Step("graph_expand", {"mode": "callees", "depth": 2}), Step("graph_expand", {"mode": "callers", "depth": 1})]
    elif intent == "dependency_lookup":
        s.append(Step("graph_expand", {"mode": "callers", "depth": 2}))
    elif intent == "impact_analysis":
        s.append(Step("graph_expand", {"mode": "impact", "depth": 3}))
    elif intent == "security":
        s.insert(0, Step("security_scan"))
    elif intent == "log_investigation":
        s.insert(0, Step("log_analysis"))
    elif intent == "multimodal":
        s.insert(0, Step("image_search"))
        s.append(Step("search_keyword", {"docs_only": True}))
    elif intent == "docs_question":
        s.append(Step("search_keyword", {"docs_only": True}))
    return s


_FOLLOW_START = re.compile(r"^\s*(?:and|also|but|so|then|what about|how about|what if|what else|why|tell me more|more details|"
                           r"can you (?:elaborate|explain|expand|show)|could you (?:elaborate|explain|expand|show)|same|ok|okay)\b", re.I)
_ANAPHORA = re.compile(r"\b(?:it|its|they|them|their|those|above|previous|earlier|former|latter|the same)\b", re.I)
_PREP = r"(?:(?:from|in|on|to|with|by|for|of|at|about)\s+)?"
_ASK = re.compile(r"(?:^\s*(?:and\s+|but\s+|also\s+)?|[,;?]\s*(?:and\s+)?|\band\s+)" + _PREP + r"(?:what|which|how|why|where|who|when)\b", re.I)
_MULTI_PART = re.compile(r"\b(?:compare|difference between|differences|versus|vs\.?|relationship between|relate to|both|end[- ]to[- ]end|"
                         r"across|trade-?offs?|pros and cons)\b", re.I)
_SPLIT_AND = re.compile(r"\s*(?:,\s*)?\b(?:and|also|then|plus)\b\s+(?=(?:which|what|how|why|where|who|when)\b)", re.I)
MAX_SUB_QUESTIONS = 4


@dataclass
class Routing:
    route: str = "simple"
    reasons: list = field(default_factory=list)
    standalone: str = ""
    rewritten: str = ""
    keywords: str = ""
    sub_questions: list = field(default_factory=list)
    contextualized: bool = False


def follow_up_reasons(question: str, has_history: bool, entity_count: int) -> list[str]:
    if not has_history:
        return []
    out = []
    if _FOLLOW_START.match(question):
        out.append("starts with a continuation phrase")
    if _ANAPHORA.search(question):
        out.append("refers back to earlier turns (pronoun or 'previous/above')")
    if len(question.split()) < 6 and entity_count == 0:
        out.append("very short and names no entity")
    return out


def complexity_reasons(question: str) -> list[str]:
    out = []
    n_q = len(_ASK.findall(question))
    if question.count("?") >= 2:
        out.append("several questions in one message")
    if n_q >= 2:
        out.append(f"{n_q} question words (several asks)")
    if _MULTI_PART.search(question):
        out.append("comparison or multi-part wording")
    if len(question.split()) >= 28:
        out.append("long question")
    return out


def _json_call(llm, system: str, user: str, max_tokens: int) -> dict:
    try:
        out = llm.chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                       max_tokens=max_tokens, json_mode=True)
        data = json.loads(out)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _clean_text(value, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def rule_contextualize(question: str, recent: list[dict]) -> str:
    users = [t for t in recent if t["role"] == "user"]
    assistants = [t for t in recent if t["role"] == "assistant"]
    prev = " ".join(users[-1]["content"].split())[:240] if users else ""
    carried = []
    if assistants:
        carried = [n for n in (assistants[-1].get("meta") or {}).get("entities", []) if n.lower() not in question.lower()][:3]
    parts = [question]
    if carried:
        parts.append("about " + ", ".join(carried))
    if prev:
        parts.append("(previous question: " + prev + ")")
    return " ".join(parts)


def contextualize(llm, question: str, summary: str, recent: list[dict]) -> str:
    if llm is not None and getattr(llm, "name", "extractive") != "extractive":
        turns = "\n".join(f"{t['role']}: {t['content'][:400]}" for t in recent[-6:])
        data = _json_call(llm,
                          "Rewrite the user's latest message as ONE fully self-contained question about a software repository, "
                          "replacing pronouns and references (it, that, the previous one) with the exact names from the conversation. "
                          "Keep identifiers and file names exactly. Do not answer it. "
                          'Reply with JSON only: {"standalone": "..."}',
                          f"Conversation summary: {summary or '(none)'}\n\nRecent turns:\n{turns}\n\nLatest message: {question}", 160)
        text = _clean_text(data.get("standalone"), 400)
        if len(text) >= 8:
            return text
    return rule_contextualize(question, recent)


def rule_decompose(question: str, kb: KnowledgeBase) -> list[str]:
    pieces: list[str] = []
    for part in re.split(r"\?+\s*", question):
        part = part.strip(" ,;")
        if not part:
            continue
        pieces += [p.strip(" ,;") for p in _SPLIT_AND.split(part) if p.strip(" ,;")]
    if len(pieces) < 2:
        return []
    first_names, _ = resolve_names(kb, extract_names(pieces[0]))
    out = []
    for i, p in enumerate(pieces[:MAX_SUB_QUESTIONS]):
        if i > 0 and _ANAPHORA.search(p) and first_names and not resolve_names(kb, extract_names(p))[0]:
            p = f"{p} ({', '.join(first_names)})"
        out.append(p.rstrip("?") + "?")
    return out


def decompose(llm, question: str, kb: KnowledgeBase) -> tuple[str, str, list[str]]:
    if llm is not None and getattr(llm, "name", "extractive") != "extractive":
        data = _json_call(llm,
                          "You prepare a complex question about a software repository for retrieval. Produce: "
                          "rewritten (one clear self-contained version of the question), keywords (4-10 likely identifiers, file names and "
                          "domain terms), sub_questions (exactly one self-contained question for each distinct ask in the original "
                          "question, 2-4 in total; resolve pronouns; keep identifiers exact; never add aspects the user did not ask about). "
                          'Reply with JSON only: {"rewritten": "...", "keywords": "...", "sub_questions": ["...", "..."]}',
                          question, 400)
        subs = [x for x in (_clean_text(v, 220) for v in (data.get("sub_questions") or []) if isinstance(v, str)) if len(x) >= 8]
        if subs:
            cap = min(MAX_SUB_QUESTIONS, max(2, len(_ASK.findall(question)), question.count("?")))
            return (_clean_text(data.get("rewritten"), 400), _clean_text(data.get("keywords"), 200), subs[:cap])
    return expand_identifiers(question), "", rule_decompose(question, kb)


def analyze_query(kb: KnowledgeBase, question: str, llm=None, summary: str = "", recent: Optional[list[dict]] = None) -> Routing:
    recent = recent or []
    _, ids = resolve_names(kb, extract_names(question))
    fu = follow_up_reasons(question, bool(recent or summary), len(ids))
    standalone = contextualize(llm, question, summary, recent) if fu else question
    cx = complexity_reasons(question)
    r = Routing(standalone=standalone, contextualized=bool(fu))
    if cx:
        rewritten, keywords, subs = decompose(llm, standalone, kb)
        r.rewritten, r.keywords, r.sub_questions = rewritten, keywords, subs
        r.route, r.reasons = "complex", cx + (["follow-up resolved first: " + "; ".join(fu)] if fu else [])
    elif fu:
        r.route, r.reasons = "follow_up", fu
    else:
        r.route, r.reasons = "simple", ["standalone single question: retrieved directly"]
    return r


def understand(kb: KnowledgeBase, routing: Routing) -> Understanding:
    q = routing.standalone
    intent = classify_intent(q)
    texts = [q] + routing.sub_questions
    names, ids = resolve_names(kb, [n for t in texts for n in extract_names(t)])
    filters: dict = {}
    if intent == "docs_question":
        filters["categories"] = ["doc_config", "pdf"]
    steps = plan_steps(intent, bool(ids), kb.vector is not None)
    for sq in routing.sub_questions:
        sub_intent = classify_intent(sq)
        if sub_intent != intent:
            for st in plan_steps(sub_intent, bool(ids), kb.vector is not None):
                if all((st.tool, st.args) != (x.tool, x.args) for x in steps):
                    steps.append(st)
    queries = [q]
    for extra in [routing.rewritten, routing.keywords] + routing.sub_questions:
        if extra and extra.strip() and extra not in queries:
            queries.append(extra)
    return Understanding(intent, names, ids, steps, filters, queries, routing.keywords)
