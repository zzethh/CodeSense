from __future__ import annotations

import ast
import re
from typing import Optional

from ..index import KnowledgeBase
from . import guardrails as gr
from .analysis import Analyzer
from .llm import LLMError, get_llm
from .retrieval import Evidence, number, to_citation
from .tools import Toolbox
from .tracing import Tracer

MAX_SOURCE_CHARS = 6000
_DANGEROUS = re.compile(r"\b(?:os\.system|os\.popen|subprocess\.|eval\(|exec\(|socket\.|shutil\.rmtree|os\.remove|os\.rmdir|"
                        r"requests\.(?:get|post|put|delete)|urllib\.request|__import__)")
_WRITE_OPEN = re.compile(r"open\([^)]*['\"][wax]\+?b?['\"]")
_FENCE = re.compile(r"```(?:python|py|javascript|js|typescript|ts)?\n(.*?)```", re.S)

SYSTEM = """You write unit tests for one function or class of an existing repository.
Rules: output a short paragraph starting with "BEHAVIOR:" describing what the target does (only what the shown source supports),
then ONE fenced code block with the tests. Tests must be deterministic and safe: no network, no subprocess, no file writes,
no real database; mock external collaborators. Import the target exactly as instructed. Cover the normal case, edge cases and
documented errors. Do not invent behaviour that is not visible in the source."""


class TestGenerator:
    __test__ = False

    def __init__(self, kb: KnowledgeBase, llm=None):
        self.kb = kb
        self.llm = llm if llm is not None else get_llm()
        self.helper = Analyzer(kb, self.llm)

    def generate(self, target: str, framework: str = "pytest") -> dict:
        tracer = Tracer()
        eid = self._resolve(target)
        if eid is None:
            return {"target": target, "file": None, "behavior": "", "tests_code": "", "framework": framework,
                    "syntax_valid": False, "existing_tests": [], "citations": [], "mode": {"llm": "extractive"},
                    "warnings": [f"Target {target!r} did not match any function, method or class in the repository."]}
        e = self.kb.entities[eid]
        warnings: list[str] = ["Generated tests are suggestions for review. They have NOT been executed."]
        src = self.kb.snippet(e.file, e.start_line, e.end_line)[:MAX_SOURCE_CHARS]
        src, _ = gr.redact_secrets(src)
        ev = [Evidence(chunk=c, score=1.0, sources={"target"}) for c in self.kb.chunks_for_entity(eid)[:1]]
        tb = Toolbox(self.kb, tracer)
        existing = tb.test_inspect(eid, limit=4)
        callers = [Evidence(chunk=c, score=0.5, sources={"caller"}) for h in self.kb.graph.callers(eid, 1, "medium")[:2]
                   if not self.kb.entities[h["id"]].meta.get("is_test") for c in self.kb.chunks_for_entity(h["id"])[:1]]
        number(ev + existing + callers)
        module = self._module_path(e.file)
        lang = self.kb.entities[f"file:{e.file}"].meta.get("language")
        used_llm, behavior, code = False, "", ""
        if getattr(self.llm, "name", "extractive") != "extractive":
            try:
                with tracer.span("llm"):
                    out = self.llm.chat([{"role": "system", "content": SYSTEM},
                                         {"role": "user", "content": self._prompt(e, src, module, framework, existing, callers, lang)}],
                                        max_tokens=1500)
                m = _FENCE.search(out)
                code = m.group(1).strip() if m else ""
                behavior = re.sub(r"^BEHAVIOR:\s*", "", out[: m.start()] if m else out).strip()
                used_llm = bool(code)
            except LLMError as exc:
                warnings.append(f"LLM unavailable ({str(exc)[:80]}); used a template.")
        if not code:
            behavior, code = self._template(e, src, module, framework, lang, warnings)
        valid = True
        if lang == "python":
            try:
                ast.parse(code)
            except SyntaxError as exc:
                valid = False
                warnings.append(f"Generated code has a syntax error at line {exc.lineno}; fix before use.")
        elif code:
            valid = bool(code.strip())
        if _DANGEROUS.search(code) or _WRITE_OPEN.search(code):
            warnings.append("The generated code contains potentially unsafe calls (network / subprocess / file writes / eval). "
                            "Review and remove them before running.")
        code, _ = gr.redact_secrets(code)
        citations = [to_citation(x) for x in ev + existing + callers]
        return {"target": e.qualified_name, "file": e.file, "behavior": behavior, "tests_code": code, "framework": framework,
                "syntax_valid": valid, "existing_tests": [x.chunk.title or x.chunk.file for x in existing],
                "warnings": warnings, "citations": citations, "mode": {"llm": self.llm.name if used_llm else "extractive"}}

    def _resolve(self, target: str) -> Optional[str]:
        eid = self.helper._resolve_target(target)
        if eid and self.kb.entities[eid].type in ("function", "method", "class"):
            return eid
        for e in self.kb.graph.find(target, types=["function", "method", "class"], limit=5):
            if not e.meta.get("is_test"):
                return e.id
        return None

    def _module_path(self, file: str) -> str:
        parts = file[:-3].split("/") if file.endswith(".py") else file.split("/")
        d = len(parts) - 1
        while d > 0 and f"file:{'/'.join(parts[:d])}/__init__.py" in self.kb.entities:
            d -= 1
        mod = ".".join(parts[d:])
        return mod[: -len(".__init__")] if mod.endswith(".__init__") else mod

    def _prompt(self, e, src, module, framework, existing, callers, lang) -> str:
        names = e.qualified_name.split(".")
        imp = f"from {module} import {names[0]}" if lang == "python" else f"(import the target from {e.file})"
        parts = [f"Framework: {framework}. Language: {lang}.", f"Target: {e.type} `{e.qualified_name}` in {e.file}.",
                 f"Import it like this: {imp}", f"Source:\n```\n{src}\n```"]
        if e.docstring:
            parts.append(f"Docstring: {e.docstring[:500]}")
        for c in callers[:2]:
            parts.append(f"Example caller ({c.chunk.file}):\n```\n{c.chunk.text[:600]}\n```")
        for t in existing[:2]:
            parts.append(f"Existing test for style ({t.chunk.file}):\n```\n{t.chunk.text[:600]}\n```")
        return "\n\n".join(parts)

    def _template(self, e, src, module, framework, lang, warnings) -> tuple[str, str]:
        warnings.append("No LLM was available: this is a template skeleton; fill in the arrange/assert parts.")
        if lang != "python":
            return (f"{e.type} `{e.qualified_name}` in {e.file}.", "")
        name = e.name
        behavior = (e.docstring.strip().split("\n\n")[0] if e.docstring else f"{e.type} `{e.qualified_name}` ({e.signature}).")
        raises = re.findall(r"(?:Raises|:raises)\s*:?\s*\n?\s*([A-Z]\w*(?:Error|Exception))", e.docstring or "")
        args = ""
        try:
            node = ast.parse(re.sub(r"^\s+", "", src, count=1) if src[:1].isspace() else src).body[0]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = ", ".join(a.arg for a in node.args.args if a.arg not in ("self", "cls"))
        except SyntaxError:
            pass
        top = e.qualified_name.split(".")[0]
        lines = ["import pytest", f"from {module} import {top}", "", ""]
        if framework == "unittest":
            lines = ["import unittest", f"from {module} import {top}", "", "", f"class Test{top}(unittest.TestCase):",
                     f"    def test_{name}_basic(self):", f"        self.fail('fill in the arrange and assert parts for ({args})')", ""]
            return behavior, "\n".join(lines)
        lines += [f"def test_{name}_returns_expected():", f"    result = {e.qualified_name}({args})",
                  "    assert result is not None", ""]
        for exc in dict.fromkeys(raises):
            lines += ["", f"def test_{name}_raises_{exc.lower()}():", f"    with pytest.raises({exc}):", f"        {e.qualified_name}({args})"]
        return behavior, "\n".join(lines) + "\n"
