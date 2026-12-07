from __future__ import annotations

import posixpath
import re
from pathlib import Path
from typing import Optional

from ..index import KnowledgeBase
from ..normalize.entities import PathIndex
from ..normalize.models import Rel
from ..parsing.logs import frames_in
from . import answer as ans
from . import guardrails as gr
from .llm import LLMError, get_llm
from .planner import extract_names, resolve_names
from .retrieval import Evidence, number, to_citation
from .tools import Toolbox
from .tracing import Tracer
from .vision import describe_images


class Analyzer:
    def __init__(self, kb: KnowledgeBase, llm=None, trace_dir: Optional[Path] = None):
        self.kb = kb
        self.llm = llm if llm is not None else get_llm()
        self.trace_path = (trace_dir / "analysis_traces.jsonl") if trace_dir else None
        self.vision_cache = (kb.source_dir.parent / "index" / "vision_cache.json") if kb.source_dir else None
        self.idx = PathIndex(e.file for e in kb.entities.values() if e.type == "file")
        self.by_file: dict[str, list] = {}
        for e in kb.entities.values():
            if e.file and e.type in ("function", "method", "class", "table", "endpoint"):
                self.by_file.setdefault(e.file, []).append(e)

    def analyze(self, type: str, target: Optional[str] = None, question: Optional[str] = None,
                meta: Optional[dict] = None) -> dict:
        tracer = Tracer()
        tracer.calls0 = getattr(self.llm, "calls", 0)
        target, t_secrets = gr.redact_secrets(target) if target else (target, 0)
        question, q_secrets = gr.redact_secrets(question) if question else (question, 0)
        guard = {"input_flags": [], "injection_flags": [], "redactions": 0, "invalid_citations_removed": 0,
                 "unverified_links_removed": 0, "unverified_commands_removed": 0}
        text = f"{target or ''} {question or ''}"
        check = gr.validate_question(text) if text.strip() else None
        if t_secrets or q_secrets:
            guard["input_flags"].append("secret_in_question")
        if check:
            guard["input_flags"] = list(dict.fromkeys(guard["input_flags"] + check.flags))
            if check.refuse_reason:
                return self._resp(type, check.refuse_reason, [], [], 0.0, ["Request refused by guardrails."], tracer, guard, False)
        fn = {"impact": self._impact, "security": self._security, "log_rca": self._log_rca,
              "architecture_consistency": self._architecture}[type]
        with tracer.span(f"analyze:{type}", target=target):
            findings, ev, notes, summary_hint = fn(Toolbox(self.kb, tracer), target, question, tracer)
        number(ev)
        by_ev = {id(e): e for e in ev}
        for f in findings:
            f["evidence"] = [to_citation(by_ev[id(x)]) for x in f.pop("_ev", []) if id(x) in by_ev]
        guard["injection_flags"] = [{"file": e.chunk.file, "line": e.chunk.start_line, "pattern": p} for e in ev for p in e.flagged]
        summary, used_llm = self._summary(type, target, question, findings, ev, summary_hint, tracer)
        summary, red = gr.redact_secrets(summary)
        summary, leak = gr.check_output(summary, [ans.SYSTEM_PROMPT])
        allowed = "\n".join([e.text for e in ev] + [target or "", question or ""])
        summary, links, commands = gr.strip_unverified(summary, allowed)
        guard["unverified_links_removed"] = links
        guard["unverified_commands_removed"] = commands
        summary, cited, removed = gr.validate_citations(summary, {e.citation_id for e in ev})
        guard["redactions"] += red
        guard["invalid_citations_removed"] = removed
        conf = 0.0 if not findings else min(0.9, 0.4 + 0.1 * min(5, len(ev)))
        vision_used = any(e.chunk.meta.get("vision") for e in ev)
        limitations = notes + ([] if used_llm else ["No LLM was available: the summary is generated from templates."])
        if any(e.chunk.category == "image" for e in ev) and not vision_used:
            limitations.append("Images were interpreted from captions/labels only; no vision model was used.")
        resp = self._resp(type, summary, findings, [to_citation(e) for e in ev], conf, limitations, tracer, guard, used_llm, vision_used)
        tracer.flush(self.trace_path, {**(meta or {}), "type": type, "target": target, "guardrail_flags": guard["input_flags"]})
        return resp

    def _resp(self, type, summary, findings, citations, conf, limitations, tracer, guard, used_llm, vision=False) -> dict:
        label = "none" if conf == 0 else "high" if conf >= 0.7 else "medium" if conf >= 0.45 else "low"
        tracer.llm_calls = getattr(self.llm, "calls", 0) - getattr(tracer, "calls0", 0)
        return {"type": type, "summary": summary, "findings": findings, "citations": citations,
                "confidence": {"score": round(conf, 2), "label": label,
                               "reasons": [f"{len(findings)} finding(s), {len(citations)} cited source(s)"]},
                "limitations": limitations, "trace": tracer.to_dict(), "guardrails": guard,
                "mode": {"llm": self.llm.name if used_llm else "extractive", "vision": vision}}

    def _ev_for_entity(self, entity_id: str, source: str, n: int = 1) -> list[Evidence]:
        return [Evidence(chunk=c, score=1.0, sources={source}) for c in self.kb.chunks_for_entity(entity_id)[:n]]

    def _resolve_target(self, target: Optional[str]) -> Optional[str]:
        if not target:
            return None
        t = target.strip()
        if f"file:{t}" in self.kb.entities:
            return f"file:{t}"
        if "::" in t:
            path, _, name = t.partition("::")
            for e in self.by_file.get(path, []):
                if name in (e.qualified_name, e.name):
                    return e.id
        _, ids = resolve_names(self.kb, [t] + extract_names(t))
        return ids[0] if ids else None

    def _summary(self, type, target, question, findings, ev, hint, tracer) -> tuple[str, bool]:
        det = hint
        if getattr(self.llm, "name", "extractive") == "extractive" or not ev:
            return det, False
        blocks = "\n\n".join(f"[{e.citation_id}] {e.chunk.file}:{e.chunk.start_line}-{e.chunk.end_line} ({e.chunk.kind})\n<<<\n{e.text[:900]}\n>>>" for e in ev[:12])
        facts = "\n".join(f"- {f['title']} ({f.get('severity') or 'info'}): {f['description'][:200]}" for f in findings[:15])
        try:
            with tracer.span("llm_summary"):
                out = self.llm.chat([
                    {"role": "system", "content": ans.SYSTEM_PROMPT},
                    {"role": "user", "content": f"Task: {type.replace('_', ' ')} for target {target or 'whole repository'}.\n"
                                                f"{('Question: ' + question) if question else ''}\n"
                                                f"Deterministic findings:\n{facts}\n\nEvidence:\n{blocks}\n\n"
                                                "Write a concise summary (max 150 words) of what the findings mean, citing evidence numbers. "
                                                "Do not add findings that are not listed."}], max_tokens=500)
            return (out, True) if out.strip() else (det, False)
        except LLMError:
            return det, False

    def _impact(self, tb: Toolbox, target, question, tracer):
        eid = self._resolve_target(target) or (resolve_names(self.kb, extract_names(question or ""))[1] or [None])[0]
        if not eid:
            return [], [], [f"Target {target!r} did not match any entity in the repository."], "Target not found."
        e = self.kb.entities[eid]
        hits = self.kb.graph.impact(eid, depth=3, min_confidence="medium")
        ev = self._ev_for_entity(eid, "impact_target")
        findings, tests = [], []
        for h in hits[:25]:
            he = self.kb.entities[h["id"]]
            items = self._ev_for_entity(he.id, "impact")
            ev += items
            via = h["via"]
            desc = (f"{he.type} `{he.qualified_name}` ({he.file}:{he.start_line}) depends on the target at distance {h['depth']} "
                    f"through {via['rel']} [{via.get('confidence')}].")
            findings.append({"title": f"{he.type}: {he.qualified_name}", "severity": "high" if h["depth"] == 1 else "medium" if h["depth"] == 2 else "low",
                             "description": desc, "_ev": items})
            if he.meta.get("is_test"):
                tests.append(he.qualified_name)
        direct = sum(1 for h in hits if h["depth"] == 1)
        hint = (f"Changing `{e.qualified_name}` ({e.file}) may affect {len(hits)} component(s): {direct} directly. "
                + (f"Tests that exercise it: {', '.join(tests[:5])}." if tests else "No tests were found among the dependents."))
        notes = ["Impact comes from the static call/import graph; dynamic dispatch and reflection are not visible."]
        if len(hits) > 25:
            notes.append(f"Showing the nearest 25 of {len(hits)} dependents.")
        return findings, ev, notes, hint

    def _security(self, tb: Toolbox, target, question, tracer):
        eid = self._resolve_target(target)
        scope = None if eid else target
        ev, raw = tb.security_scan(scope=scope, entity_ids=[eid] if eid else None)
        findings = []
        for f, item in zip(raw, ev):
            findings.append({"title": f"{f['rule']} at {f['file']}:{f['line']}", "severity": f["severity"],
                             "description": f"Potential issue: {f['why']}", "_ev": [item]})
        if raw:
            top = {}
            for f in raw:
                top[f["rule"]] = top.get(f["rule"], 0) + 1
            hint = ("Static pattern scan found potential issues (manual review required): "
                    + ", ".join(f"{k} x{v}" for k, v in sorted(top.items(), key=lambda x: -x[1])) + ".")
        else:
            hint = "The static scan found no matches for its rule set in the selected scope."
        notes = ["Pattern-based scan only: findings are potential issues, not confirmed vulnerabilities, and absence of findings is not proof of safety.",
                 "Test files are excluded."]
        return findings, ev, notes, hint

    def _log_rca(self, tb: Toolbox, target, question, tracer):
        text = f"{question or ''}\n"
        ev: list[Evidence] = []
        findings = []
        pasted = frames_in(text)
        sources = [("pasted trace", fp, ln, fn) for fp, ln, fn in pasted]
        if not pasted:
            q = (target or "") + " " + (question or "")
            logs = tb.log_analysis(q.strip() or "error exception", k=4)
            ev += [e for e in logs if e.chunk.kind in ("log_error", "test_failure", "log_summary")]
            for e in [x for x in ev if x.chunk.kind in ("log_error", "test_failure")]:
                for dst, _, m in self.kb.graph.neighbors(e.chunk.entity_id, [Rel.FAILS_AT], "out"):
                    code = self._ev_for_entity(dst, "log_analysis")
                    ev += code
                    d = self.kb.entities[dst]
                    findings.append({"title": f"Failure location: {d.qualified_name}", "severity": "high",
                                     "description": f"`{e.chunk.title}` (log {e.chunk.file}:{e.chunk.start_line}) fails at {m.get('code_file')}:{m.get('code_line')} in `{d.qualified_name}`"
                                                    + (f" raising {m['exception']}" if m.get("exception") else "") + ".",
                                     "_ev": [e] + code})
        for _, fp, ln, fn in sources:
            f = self._frame_file(fp, fn)
            if not f:
                continue
            sym = next((s for s in sorted(self.by_file.get(f, []), key=lambda s: (s.end_line or 0) - (s.start_line or 0))
                        if s.type in ("function", "method") and s.start_line and s.end_line and s.start_line <= ln <= s.end_line), None)
            code = self._ev_for_entity(sym.id, "log_analysis") if sym else self._ev_for_entity(f"file:{f}", "log_analysis")
            ev += code
            findings.append({"title": f"Stack frame in {posixpath.basename(f)}:{ln}", "severity": "medium",
                             "description": f"Frame `{fn}` at {f}:{ln}" + (f" is inside `{sym.qualified_name}`." if sym else "."), "_ev": code})
        exc = re.search(r"\b((?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*(?:Error|Exception))\b", text)
        if exc:
            ev += [Evidence(chunk=h.chunk, score=h.score, sources={"log_analysis"}) for h in self.kb.search_keyword(exc.group(1), 2, None)]
        if not findings and not ev:
            return [], [], ["No log events or resolvable stack frames were found for this request."], "No evidence found."
        hint = (f"{len(findings)} location(s) in the repository are implicated; the innermost/first listed is the most likely origin."
                if findings else "Related log entries were found but none could be mapped to repository code.")
        return findings, ev, ["Stack frames outside the repository (libraries, other machines) are skipped; the root cause may lie there."], hint

    def _frame_file(self, fp: str, fn: str) -> Optional[str]:
        t = fp.replace("\\", "/")
        if any(s in t for s in ("site-packages", "dist-packages", "node_modules", "<frozen")):
            return None
        parts = [p for p in t.split("/") if p not in ("", ".")]
        for k in range(len(parts), 0, -1):
            tail = "/".join(parts[-k:])
            hits = [p for p in self.idx.by_name.get(parts[-1], []) if p == tail or p.endswith("/" + tail)]
            if hits:
                return min(hits, key=len) if len(hits) == 1 else None
        return None

    def _architecture(self, tb: Toolbox, target, question, tracer):
        kb = self.kb
        fe = kb.entities.get(f"file:{target}") if target else None
        cat = fe.meta.get("category") if fe else None
        if cat == "image" or (fe and cat == "doc_config" and target and target.endswith(".md")):
            return self._diagram_vs_code(tb, fe, tracer)
        if cat == "api_spec":
            return self._spec_vs_code(fe)
        if cat == "sql":
            return self._schema_vs_code(fe)
        specs = [e for e in kb.entities.values() if e.type == "file" and e.meta.get("category") in ("api_spec", "sql")]
        if specs and not target:
            f, ev, notes, hint = [], [], [], ""
            for s in specs[:3]:
                a, b, c, d = self._spec_vs_code(s) if s.meta["category"] == "api_spec" else self._schema_vs_code(s)
                f += a
                ev += b
                notes += c
                hint += d + " "
            return f, ev, list(dict.fromkeys(notes)), hint.strip()
        return [], [], ["No usable target. Pass an image/doc path (diagram vs code), an OpenAPI file, or a .sql file as `target`."], \
            "No architecture artefact was specified or found."

    def _entities_named(self, text: str) -> list[str]:
        _, ids = resolve_names(self.kb, extract_names(text), limit=12)
        return [i for i in ids if self.kb.entities[i].type != "file" or self.kb.entities[i].meta.get("category") == "source_code"]

    def _diagram_vs_code(self, tb: Toolbox, fe, tracer):
        kb = self.kb
        ev: list[Evidence] = []
        findings: list[dict] = []
        img_ents = [fe.id] if fe.meta.get("category") == "image" else [
            d for d, _, _ in kb.graph.neighbors(fe.id, [Rel.REFERENCES_IMAGE], "out")]
        text_parts: list[str] = []
        for iid in img_ents[:3]:
            items = self._ev_for_entity(iid, "diagram")
            ev += items
            describe_images(self.llm, kb.source_dir, items, self.vision_cache)
            text_parts += [i.chunk.text + " " + i.text for i in items]
            for doc, _, meta in kb.graph.neighbors(iid, [Rel.REFERENCES_IMAGE], "in"):
                for c in kb.chunks_for_entity(doc):
                    if c.kind == "doc_section" and c.title == meta.get("heading"):
                        ev.append(Evidence(chunk=c, score=0.9, sources={"diagram_doc"}))
                        text_parts.append(c.text)
            for dst, _, m in kb.graph.neighbors(iid, [Rel.DEPICTS], "out"):
                text_parts.append(kb.entities[dst].qualified_name)
        ids = self._entities_named(" ".join(text_parts))
        for iid in img_ents:
            ids += [d for d, _, _ in kb.graph.neighbors(iid, [Rel.DEPICTS], "out")]
        ids = list(dict.fromkeys(ids))
        for i in ids[:10]:
            e = kb.entities[i]
            items = self._ev_for_entity(i, "diagram_code")
            ev += items
            findings.append({"title": f"Component `{e.name}` maps to code", "severity": "info",
                             "description": f"`{e.qualified_name}` ({e.type}) is defined at {e.file}:{e.start_line}-{e.end_line}.", "_ev": items})
        for a in range(len(ids[:6])):
            for b in range(a + 1, len(ids[:6])):
                path = kb.graph.path(ids[a], ids[b], [Rel.CALLS, Rel.IMPORTS, Rel.INHERITS], cutoff=3)
                ea, eb = kb.entities[ids[a]], kb.entities[ids[b]]
                if path:
                    findings.append({"title": f"Dependency confirmed: {ea.name} <-> {eb.name}", "severity": "info",
                                     "description": f"A code path of length {len(path) - 1} links `{ea.qualified_name}` and `{eb.qualified_name}`.",
                                     "_ev": []})
                else:
                    findings.append({"title": f"No code dependency found: {ea.name} / {eb.name}", "severity": "low",
                                     "description": f"The diagram/section mentions both, but no call/import/inheritance path (<=3 hops) connects `{ea.qualified_name}` and `{eb.qualified_name}`. This may indicate drift or an indirect (runtime) relationship.",
                                     "_ev": []})
        if not ids:
            findings.append({"title": "No diagram component could be mapped to code", "severity": "medium",
                             "description": "None of the names found in the diagram labels, caption or surrounding section match a class, function or file in the repository.",
                             "_ev": []})
        hint = (f"{len(ids)} component(s) named by the diagram and its section were mapped to code; "
                f"{sum(1 for f in findings if f['severity'] == 'low')} pair(s) have no code-level dependency.")
        notes = ["Components are identified from the caption/section text, SVG labels and (if available) a vision description; unlabeled shapes are not analysed."]
        return findings, ev, notes, hint

    def _spec_vs_code(self, fe):
        kb = self.kb
        ev, findings = [], []
        eps = [e for e in kb.entities.values() if e.type == "endpoint" and e.file == fe.file]
        missing = 0
        for ep in eps:
            handlers = [s for s, _, _ in kb.graph.neighbors(ep.id, [Rel.IMPLEMENTS], "in")]
            items = self._ev_for_entity(ep.id, "api_spec")
            ev += items
            if handlers:
                h = kb.entities[handlers[0]]
                ev += self._ev_for_entity(h.id, "api_impl")
                findings.append({"title": f"{ep.name} implemented", "severity": "info",
                                 "description": f"Handled by `{h.qualified_name}` ({h.file}:{h.start_line}).", "_ev": items})
            else:
                missing += 1
                findings.append({"title": f"{ep.name}: no handler found", "severity": "medium",
                                 "description": "No route decorator or operationId in the code matches this endpoint.", "_ev": items})
        spec_routes = {(ep.qualified_name.split(" ", 1)[0], re.sub(r"\{[^}]*\}", "{}", ep.qualified_name.split(" ", 1)[1].rstrip("/"))) for ep in eps}
        extra = 0
        for e in kb.entities.values():
            for r in e.meta.get("routes", []) if e.type in ("function", "method") and not e.meta.get("is_test") else []:
                key = (r["method"], re.sub(r"\{[^}]*\}|<[^>]*>", "{}", r["path"].rstrip("/")))
                if not any(m == key[0] and (p == key[1] or p.endswith(key[1])) for m, p in spec_routes) and extra < 10:
                    extra += 1
                    items = self._ev_for_entity(e.id, "api_impl")
                    ev += items
                    findings.append({"title": f"Route without spec entry: {r['method']} {r['path']}", "severity": "low",
                                     "description": f"`{e.qualified_name}` ({e.file}:{e.start_line}) serves it but {fe.file} does not list it.", "_ev": items})
        hint = f"{len(eps) - missing}/{len(eps)} spec endpoints have an identified handler; {extra} code route(s) are missing from the spec."
        return findings, ev, ["Handlers are matched through Python route decorators and operationId only; router prefixes are not resolved."], hint

    def _schema_vs_code(self, fe):
        kb = self.kb
        ev, findings = [], []
        tables = [e for e in kb.entities.values() if e.type == "table" and e.file == fe.file]
        unmapped = 0
        for t in tables:
            models = [s for s, _, _ in kb.graph.neighbors(t.id, [Rel.MAPS_TO], "in")]
            items = self._ev_for_entity(t.id, "schema")
            ev += items
            if models:
                m = kb.entities[models[0]]
                ev += self._ev_for_entity(m.id, "orm")
                findings.append({"title": f"Table {t.name} mapped", "severity": "info",
                                 "description": f"Mapped by ORM class `{m.qualified_name}` ({m.file}:{m.start_line}).", "_ev": items})
            else:
                unmapped += 1
                findings.append({"title": f"Table {t.name}: no ORM model found", "severity": "low",
                                 "description": "No class declares this table via __tablename__ / db_table.", "_ev": items})
        hint = f"{len(tables) - unmapped}/{len(tables)} tables map to an ORM class."
        return findings, ev, ["Only explicit __tablename__ / Django db_table mappings are detected."], hint
