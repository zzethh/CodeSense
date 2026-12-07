from __future__ import annotations

import os
from pathlib import Path
from typing import Optional, TypedDict

from langgraph.graph import END, StateGraph

from ..index import KnowledgeBase
from . import answer as ans
from . import guardrails as gr
from .llm import LLMError, get_llm
from .planner import Routing, Understanding, analyze_query, docs_filter, expand_identifiers, understand
from .retrieval import Evidence, assemble_context, coverage, rerank, rrf, to_citation
from .tools import Toolbox
from .tracing import Tracer
from .vision import describe_images

MAX_ITERATIONS = 2
COVERAGE_THRESHOLD = float(os.environ.get("CODESENSE_COVERAGE_THRESHOLD", "0.45"))
_TOOL_WEIGHT = {"entity_lookup": 1.6, "graph_expand": 1.0, "image_search": 1.3, "log_analysis": 1.3,
                "security_scan": 1.6, "search_keyword": 1.0, "search_vector": 1.0}


class State(TypedDict, total=False):
    question: str
    history: list[dict]
    top_k: int
    tracer: Tracer
    check: gr.InputCheck
    summary: str
    routing: Routing
    plan: Understanding
    iteration: int
    candidates: dict[str, Evidence]
    evidence: list[Evidence]
    cov: float
    sufficient: bool
    answer: str
    abstained: bool
    abstain_reason: Optional[str]
    used_llm: bool
    vision_used: int
    calls0: int
    cited: set
    invalid_removed: int
    guard: dict
    response: dict


class AgentRunner:

    def __init__(self, kb: KnowledgeBase, llm=None, trace_dir: Optional[Path] = None):
        self.kb = kb
        self.llm = llm if llm is not None else get_llm()
        self.trace_path = (trace_dir / "chat_traces.jsonl") if trace_dir else None
        self.vision_cache = (kb.source_dir.parent / "index" / "vision_cache.json") if kb.source_dir else None
        self.graph = self._build()

    def chat(self, question: str, history: Optional[list[dict]] = None, top_k: int = 8, summary: str = "",
             meta: Optional[dict] = None) -> dict:
        tracer = Tracer()
        out = self.graph.invoke({"question": question, "history": history or [], "summary": summary, "top_k": top_k, "tracer": tracer,
                                 "iteration": 1,
                                 "guard": {"input_flags": [], "injection_flags": [], "redactions": 0,
                                           "unverified_links_removed": 0, "unverified_commands_removed": 0}})
        resp = out["response"]
        tracer.llm_calls = getattr(self.llm, "calls", 0) - out.get("calls0", 0)
        resp["trace"] = tracer.to_dict()
        tracer.flush(self.trace_path, {**(meta or {}), "question": question[:300], "intent": resp["plan"]["intent"],
                                       "route": resp["plan"].get("route"), "abstained": resp["abstained"],
                                       "confidence": resp["confidence"]["label"],
                                       "guardrail_flags": resp["guardrails"].get("input_flags", [])})
        return resp

    def _build(self):
        g = StateGraph(State)
        for name, fn in [("validate", self.n_validate), ("route", self.n_route), ("plan", self.n_plan), ("retrieve", self.n_retrieve),
                         ("rewrite", self.n_rewrite), ("abstain", self.n_abstain), ("vision", self.n_vision),
                         ("generate", self.n_generate), ("verify", self.n_verify), ("finalize", self.n_finalize)]:
            g.add_node(name, fn)
        g.set_entry_point("validate")
        g.add_conditional_edges("validate", lambda s: "finalize" if s.get("abstained") else "route")
        g.add_edge("route", "plan")
        g.add_edge("plan", "retrieve")
        g.add_conditional_edges("retrieve", self.route_after_retrieve,
                                {"generate": "vision", "rewrite": "rewrite", "abstain": "abstain"})
        g.add_edge("rewrite", "retrieve")
        g.add_edge("vision", "generate")
        g.add_edge("generate", "verify")
        g.add_edge("verify", "finalize")
        g.add_edge("abstain", "finalize")
        g.add_edge("finalize", END)
        return g.compile()

    def n_validate(self, s: State) -> dict:
        with s["tracer"].span("validate") as info:
            check = gr.validate_question(s["question"])
            info["flags"] = check.flags
        guard = {**s["guard"], "input_flags": check.flags}
        calls0 = getattr(self.llm, "calls", 0)
        if check.refuse_reason:
            return {"calls0": calls0, "check": check, "abstained": True, "answer": check.refuse_reason, "evidence": [], "cov": 0.0,
                    "abstain_reason": "refused", "guard": {**guard, "abstained_reason": "refused"}, "used_llm": False,
                    "cited": set(), "invalid_removed": 0, "vision_used": 0}
        return {"calls0": calls0, "check": check, "guard": guard}

    def n_route(self, s: State) -> dict:
        with s["tracer"].span("route") as info:
            routing = analyze_query(self.kb, s["check"].question, self.llm, s.get("summary", ""), s["history"])
            info.update({"route": routing.route, "reasons": routing.reasons, "standalone": routing.standalone[:200],
                         "rewritten": routing.rewritten[:200], "sub_questions": routing.sub_questions})
        return {"routing": routing}

    def n_plan(self, s: State) -> dict:
        with s["tracer"].span("understand_and_plan") as info:
            plan = understand(self.kb, s["routing"])
            info.update({"intent": plan.intent, "entities": plan.entity_names, "steps": [x.tool for x in plan.steps],
                         "queries": len(plan.search_queries)})
        return {"plan": plan}

    def n_retrieve(self, s: State) -> dict:
        plan, tracer, kb, routing = s["plan"], s["tracer"], self.kb, s["routing"]
        tb = Toolbox(kb, tracer)
        focus = [routing.standalone] + routing.sub_questions
        broaden = s["iteration"] > 1
        with tracer.span("retrieve", iteration=s["iteration"]) as info:
            rankings: dict[str, list[str]] = {}
            weights: dict[str, float] = {}
            cands: dict[str, Evidence] = dict(s.get("candidates") or {}) if broaden else {}
            near: set[str] = set()
            reserve: list[Evidence] = []
            sub_labels: dict[str, list[str]] = {sq: [] for sq in routing.sub_questions}
            k = 40 if broaden else 20

            def take(label: str, items: list[Evidence], tool: str) -> None:
                if not items:
                    return
                rankings[label] = [e.chunk.id for e in items]
                weights[label] = _TOOL_WEIGHT[tool]
                for e in items:
                    cur = cands.get(e.chunk.id)
                    if cur is None:
                        cands[e.chunk.id] = e
                    else:
                        cur.sources |= e.sources

            anchors = list(plan.entity_ids)
            for i, step in enumerate(plan.steps):
                a = step.args
                if step.tool == "entity_lookup":
                    items, ids = tb.entity_lookup(plan.entity_names)
                    take("entity", items, "entity_lookup")
                    anchors = ids or anchors
                elif step.tool in ("search_keyword", "search_vector"):
                    queries = [expand_identifiers(plan.search_queries[0])] if a.get("expanded") else plan.search_queries
                    f = None if broaden else (docs_filter() if a.get("docs_only") else None)
                    fn = tb.search_keyword if step.tool == "search_keyword" else tb.search_vector
                    for qi, q in enumerate(queries):
                        if q.strip():
                            label = f"{step.tool}:{i}:{qi}"
                            take(label, fn(q, k, f), step.tool)
                            if q in sub_labels and label in rankings:
                                sub_labels[q].append(label)
                elif step.tool == "graph_expand" and anchors:
                    items, reached = tb.graph_expand(anchors, a.get("mode", "neighbors"), a.get("depth", 1))
                    near |= reached
                    take(f"graph:{i}", items, "graph_expand")
                elif step.tool == "image_search":
                    for fi, fq in enumerate(focus):
                        found = tb.image_search(fq)
                        take(f"image:{fi}", found, "image_search")
                        first = next((e for e in found if e.chunk.category == "image"), None)
                        if first is not None and not any(r.chunk.category == "image" for r in reserve):
                            reserve.append(cands.get(first.chunk.id, first))
                elif step.tool == "log_analysis":
                    for fi, fq in enumerate(focus):
                        take(f"log:{fi}", tb.log_analysis(fq), "log_analysis")
                elif step.tool == "security_scan":
                    items, _ = tb.security_scan(entity_ids=[x for x in anchors if kb.entities[x].type != "directory"] or None)
                    take("security", items, "security_scan")

            fused = rrf(rankings, weights)
            for cid, sc in fused.items():
                cands[cid].score = sc
            q = routing.standalone
            ranked = rerank(kb, q, {cid: cands[cid] for cid in fused}, plan.intent, set(plan.entity_ids), near,
                            tests_wanted="test" in q.lower())
            for sq, labels in sub_labels.items():
                wanted = {cid for lab in labels for cid in rankings[lab][:5]}
                best = next((e for e in ranked if e.chunk.id in wanted), None)
                if best is not None and all(best.chunk.id != r.chunk.id for r in reserve):
                    reserve.append(best)
            limit = s["top_k"] + (2 if routing.route == "complex" else 0)
            evidence = assemble_context(kb, ranked, max_items=limit, reserve=reserve)
            cov = coverage(kb, q, evidence)
            anchored = any(e.chunk.entity_id in plan.entity_ids for e in evidence)
            tool_evidence = plan.intent in ("security", "log_investigation") and any(
                e.chunk.kind in ("security_finding", "log_error", "test_failure") for e in evidence)
            sufficient = bool(evidence) and (cov >= COVERAGE_THRESHOLD or anchored or tool_evidence)
            info.update({"candidates": len(cands), "context_items": len(evidence), "coverage": round(cov, 2),
                         "sufficient": sufficient, "anchors": len(anchors)})
        return {"candidates": cands, "evidence": evidence, "cov": cov, "sufficient": sufficient}

    def route_after_retrieve(self, s: State) -> str:
        if s["sufficient"]:
            return "generate"
        return "rewrite" if s["iteration"] < MAX_ITERATIONS else "abstain"

    def n_rewrite(self, s: State) -> dict:
        with s["tracer"].span("rewrite", reason="insufficient evidence", coverage=round(s["cov"], 2)):
            plan = s["plan"]
            extra = expand_identifiers(s["routing"].standalone)
            plan.search_queries = list(dict.fromkeys(plan.search_queries + ([extra] if extra else [])))
            plan.filters = {}
        return {"iteration": s["iteration"] + 1, "plan": plan}

    def n_abstain(self, s: State) -> dict:
        ev = s.get("evidence", [])
        near = "; ".join(f"{e.chunk.file}" + (f":{e.chunk.start_line}" if e.chunk.start_line else "") for e in ev[:3])
        text = ("Insufficient evidence in the repository to answer this question. "
                "The retrieved material does not mention the key terms of the question."
                + (f" Closest (unrelated?) matches: {near}." if near else ""))
        return {"abstained": True, "answer": text, "abstain_reason": "insufficient_evidence", "evidence": [],
                "used_llm": False, "cited": set(), "invalid_removed": 0, "vision_used": 0,
                "guard": {**s["guard"], "abstained_reason": "insufficient_evidence"}}

    def n_vision(self, s: State) -> dict:
        with s["tracer"].span("vision") as info:
            described = calls = 0
            if any(e.chunk.category == "image" for e in s["evidence"]):
                described, calls = describe_images(self.llm, self.kb.source_dir, s["evidence"], self.vision_cache)
            info.update({"described": described, "fresh_calls": calls})
        return {"vision_used": described}

    def n_generate(self, s: State) -> dict:
        tracer, ev = s["tracer"], s["evidence"]
        with tracer.span("generate") as info:
            used_llm = False
            text = ""
            if getattr(self.llm, "name", "extractive") != "extractive":
                try:
                    text = self.llm.chat(ans.build_messages(s["check"].question, s["history"], ev, s["plan"].intent,
                                                            s.get("summary", ""), s["routing"]))
                    used_llm = bool(text.strip())
                except LLMError as exc:
                    info["llm_error"] = str(exc)[:160]
            if not used_llm:
                text = ans.extractive_answer(s["check"].question, ev, s["plan"].intent)
            info.update({"llm": used_llm, "chars": len(text)})
        return {"answer": text, "used_llm": used_llm}

    def n_verify(self, s: State) -> dict:
        ev, guard = s["evidence"], dict(s["guard"])
        with s["tracer"].span("verify") as info:
            text, leak = gr.check_output(s["answer"], [ans.SYSTEM_PROMPT])
            text, redacted = gr.redact_secrets(text)
            allowed = "\n".join([e.text for e in ev] + [s["check"].question, s.get("summary", "")]
                                + [t["content"] for t in s["history"]])
            text, links, commands = gr.strip_unverified(text, allowed)
            guard["unverified_links_removed"] = guard.get("unverified_links_removed", 0) + links
            guard["unverified_commands_removed"] = guard.get("unverified_commands_removed", 0) + commands
            valid = {e.citation_id for e in ev if gr.range_is_valid(self.kb.entities, e.chunk.file, e.chunk.start_line,
                                                                    e.chunk.end_line, e.chunk.page)}
            text, cited, removed = gr.validate_citations(text, valid)
            if leak:
                guard["abstained_reason"] = leak
            guard["redactions"] += redacted
            guard["injection_flags"] = [{"file": e.chunk.file, "line": e.chunk.start_line, "pattern": p}
                                        for e in ev for p in e.flagged]
            info.update({"cited": sorted(cited), "invalid_removed": removed, "redactions": redacted,
                         "links_removed": links, "commands_removed": commands})
        out = {"answer": text, "cited": cited, "invalid_removed": removed, "guard": {**guard, "invalid_citations_removed": removed}}
        if s.get("used_llm") and text.strip().lower().startswith("insufficient evidence"):
            out.update({"abstained": True, "abstain_reason": "model_reported_insufficient", "cited": set(),
                        "guard": {**out["guard"], "abstained_reason": "model_reported_insufficient"}})
        return out

    def n_finalize(self, s: State) -> dict:
        ev, plan, routing = s.get("evidence", []), s.get("plan"), s.get("routing")
        cited = s.get("cited") or set()
        abstained = bool(s.get("abstained"))
        answer = s["answer"]
        limitations: list[str] = []
        shown = [e for e in ev if e.citation_id in cited]
        if not abstained and not shown and ev:
            shown = ev[:3]
            limitations.append("The answer did not cite specific sources; top retrieved evidence is shown as support.")
        used_llm = s.get("used_llm", False)
        low_edges = any(e.chunk.kind == "graph_fact" for e in shown) or plan is not None and plan.intent in ("flow_trace", "impact_analysis", "dependency_lookup")
        conf = ans.confidence_of(s.get("cov", 0.0), ev, len(cited), used_llm, abstained)
        if not abstained:
            limitations += ans.limitations_for(shown, used_llm, bool(s.get("vision_used")),
                                               any(e.flagged for e in ev), low_edges, s.get("cov", 0.0))
        if abstained and s.get("abstain_reason") == "insufficient_evidence":
            limitations.append("Retrieval found no passage covering the question's key terms after a broadened second attempt.")
        if abstained and s.get("abstain_reason") == "model_reported_insufficient":
            limitations.append("The model judged that the retrieved evidence does not answer the question.")
        citations = [to_citation(e) for e in shown]
        resp = {"answer": answer, "citations": citations, "confidence": conf, "limitations": limitations,
                "abstained": abstained,
                "plan": {"intent": plan.intent if plan else "refused", "entities": plan.entity_names if plan else [],
                         "steps": [x.tool + (":" + x.args["mode"] if "mode" in x.args else "") for x in plan.steps] if plan else [],
                         "filters": plan.filters if plan else {}, "iterations": s.get("iteration", 1),
                         "route": routing.route if routing else "simple", "route_reasons": routing.reasons if routing else [],
                         "resolved_question": routing.standalone if routing and routing.contextualized else None,
                         "rewritten_query": (routing.rewritten or None) if routing else None,
                         "sub_questions": routing.sub_questions if routing else []},
                "guardrails": s["guard"],
                "mode": {"llm": self.llm.name if used_llm else "extractive", "vision": bool(s.get("vision_used"))},
                "trace": {},
                "retrieved": [{"file": e.chunk.file, "entity_id": e.chunk.entity_id, "kind": e.chunk.kind,
                               "title": e.chunk.title} for e in ev]}
        return {"response": resp}
