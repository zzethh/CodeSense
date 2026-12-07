from codesense.parsing.code import parse_generic, parse_python

PY = '''"""mod doc"""
import os
from .utils import helper
from . import sibling

LIMIT = 3


@decorator("/x")
def top(a: int, b=2) -> str:
    """Top doc."""
    return helper(a) + os.path.join("a")


class Foo(Base):
    """Foo doc."""
    x = 1

    def method(self):
        return self.other()

    async def am(self):
        pass
'''


def test_python_symbols_lines_and_refs():
    pf = parse_python("pkg/mod.py", PY)
    syms = {s.qualified_name: s for s in pf.symbols}
    assert set(syms) == {"top", "Foo", "Foo.method", "Foo.am"}
    top = syms["top"]
    assert (top.start_line, top.end_line) == (9, 12)
    assert top.signature == "def top(a: int, b=2) -> str" and top.docstring == "Top doc."
    assert top.meta["decorators"] == ["decorator('/x')"]
    assert syms["Foo.method"].kind == "method" and syms["Foo"].kind == "class"
    assert syms["Foo"].meta["bases"] == ["Base"]
    imports = {r.target for r in pf.refs if r.kind == "import"}
    assert imports == {"os", "pkg.utils", "pkg"}
    calls = {(r.meta["caller"], r.target) for r in pf.refs if r.kind == "call"}
    assert ("top", "helper") in calls and ("Foo.method", "self.other") in calls
    kinds = [c.kind for c in pf.chunks]
    assert "module_code" in kinds and kinds.count("method") == 2
    chunk = next(c for c in pf.chunks if c.title == "Foo.method")
    assert chunk.text.startswith("    def method") and chunk.start_line == 19


def test_python_long_function_is_split():
    body = "\n".join(f"    x{i} = {i} + 1  # padding padding padding" for i in range(300))
    pf = parse_python("a.py", f"def big():\n{body}\n")
    parts = [c for c in pf.chunks if c.title == "big"]
    assert len(parts) > 1 and parts[0].start_line == 1 and parts[-1].end_line == 301


JS = '''import React from 'react';
const fs = require('fs');

export async function load(id) {
  if (id) {
    return fetchItem(id);
  }
}

export const add = (a, b) => a + b;

export class Store {
  constructor(x) {
    this.x = x;
  }
  async save(item) {
    return write(item);
  }
}
'''


def test_js_generic():
    pf = parse_generic("src/a.js", JS, "javascript")
    syms = {s.qualified_name: (s.kind, s.start_line, s.end_line) for s in pf.symbols}
    assert syms["load"] == ("function", 4, 8)
    assert syms["add"][0] == "function" and syms["add"][1] == syms["add"][2] == 10
    assert syms["Store"][0] == "class" and syms["Store.save"] == ("method", 16, 18)
    assert "Store.constructor" in syms and "if" not in {s.name for s in pf.symbols}
    assert {r.target for r in pf.refs if r.kind == "import"} == {"react", "fs"}
    assert ("load", "fetchItem") in {(r.meta["caller"], r.target) for r in pf.refs if r.kind == "call"}


GO = '''package main

import (
	"fmt"
	str "strings"
)

type Server struct {
	Name string
}

func (s *Server) Start() error {
	fmt.Println("x")
	return nil
}

func main() {
	s := Server{}
	s.Start()
}
'''


def test_go_generic():
    pf = parse_generic("main.go", GO, "go")
    syms = {s.qualified_name: (s.kind, s.start_line, s.end_line) for s in pf.symbols}
    assert syms["Server"] == ("class", 8, 10)
    assert syms["Start"] == ("function", 12, 15) and syms["main"] == ("function", 17, 20)
    assert {r.target for r in pf.refs if r.kind == "import"} == {"fmt", "strings"}


JAVA = '''package a;
import java.util.List;
public class Svc {
    private int n;
    public List<String> find(String q) throws Exception {
        return repo.search(q);
    }
    public void run();
    private static void helper() {
    }
}
'''


def test_java_generic():
    pf = parse_generic("Svc.java", JAVA, "java")
    syms = {s.qualified_name: (s.kind, s.start_line, s.end_line) for s in pf.symbols}
    assert syms["Svc"][0] == "class" and syms["Svc.find"] == ("method", 5, 7)
    assert syms["Svc.helper"] == ("method", 9, 10)
    assert "Svc.run" not in syms
    assert [r.target for r in pf.refs if r.kind == "import"] == ["java.util.List"]


def test_python_receiver_types():
    src = ("def f(repo: Repo, n: int):\n    a = Service()\n    self.b = Other()\n    repo.save(1)\n    a.run()\n"
           "    self.b.go()\n    unknown.x()\n")
    pf = parse_python("m.py", src)
    typed = {r.target: r.meta.get("receiver_type") for r in pf.refs if r.kind == "call" and r.meta.get("receiver_type")}
    assert typed == {"repo.save": "Repo", "a.run": "Service", "self.b.go": "Other"}
