import zipfile

import pytest

from codesense.normalize import Rel, load_normalized, normalize_repository
from codesense.parsing import parse_repository
from codesense.repository import RepositoryManager, State

from ..parsing.test_media import png_bytes

SVG = ('<svg xmlns="http://www.w3.org/2000/svg"><text>Browser</text><text>Order Service</text>'
       '<text>orders</text></svg>')

FILES = {
    "shop/README.md": ("# Shop\n\n## Architecture\n\n![System diagram](docs/arch.svg)\n\n"
                       "The `create_order` function in `app/service.py` uses OrderRepository.\n\n"
                       "![Screenshot](docs/ui.png)\n"),
    "shop/docs/arch.svg": SVG,
    "shop/docs/ui.png": png_bytes(4, 4),
    "shop/app/__init__.py": "",
    "shop/app/base.py": "class Base:\n    def ping(self):\n        return 1\n",
    "shop/app/repo.py": ("from .base import Base\n\nclass OrderRepository(Base):\n    def save(self, o):\n"
                         "        self.ping()\n        return o\n"),
    "shop/app/service.py": ("import os\nfrom .repo import OrderRepository\nfrom . import util as u\n\n"
                            "def create_order(o):\n    repo = OrderRepository()\n    u.clean(o)\n"
                            "    helper(o)\n    return repo.save(o)\n\ndef helper(o):\n    return os.getcwd()\n"),
    "shop/app/util.py": "def clean(o):\n    return o\n",
    "shop/app/api.py": ("from fastapi import APIRouter\nrouter = APIRouter()\n\n"
                        "@router.get('/items/{item_id}')\ndef read_item(item_id):\n    return item_id\n\n"
                        "@router.post('/items')\ndef make_item():\n    return {}\n"),
    "shop/app/models.py": ("class Order:\n    __tablename__ = 'orders'\n    id = 1\n"),
    "shop/web/main.ts": "import { x } from './lib';\nimport React from 'react';\nexport function go() { return x(); }\n",
    "shop/web/lib.ts": "export function x() { return 1; }\n",
    "shop/db/schema.sql": ("CREATE TABLE users (id INT PRIMARY KEY);\n"
                           "CREATE TABLE orders (id INT PRIMARY KEY, user_id INT REFERENCES users(id));\n"),
    "shop/openapi.yaml": ("openapi: 3.0.0\ninfo:\n  title: S\n  version: '1'\npaths:\n  /items/{item_id}:\n    get:\n"
                          "      summary: One\n      responses:\n        '200':\n          description: ok\n"
                          "  /items:\n    post:\n      operationId: make_item\n      summary: Make\n"
                          "      responses:\n        '201':\n          description: ok\n"),
    "shop/logs/app.log": ("2024-05-01 10:00:05 ERROR failed\nTraceback (most recent call last):\n"
                          "  File \"/srv/shop/app/service.py\", line 9, in create_order\n    return repo.save(o)\n"
                          "ValueError: bad\n"),
    "shop/tests/test_service.py": "class TestService:\n    def test_create(self):\n        assert 1\n",
    "shop/reports/junit.xml": ("<testsuite name='s'><testcase classname='tests.test_service.TestService' name='test_create'>"
                               "<failure message='x'>File \"/ci/shop/app/service.py\", line 6, in create_order\nAssertionError"
                               "</failure></testcase></testsuite>"),
}


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("n")
    z = tmp / "r.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for name, data in FILES.items():
            zf.writestr(name, data)
    mgr = RepositoryManager(tmp / "data")
    rid = mgr.ingest_zip(z, "r.zip").repo_id
    parse_repository(mgr, rid)
    summary = normalize_repository(mgr, rid)
    n = load_normalized(mgr, rid)
    ents = {e.id: e for e in n.entities}
    edges = {(r.type, r.src, r.dst): r for r in n.relationships}
    return mgr, rid, summary, n, ents, edges


def has(edges, t, s, d):
    return (t, s, d) in edges


def test_entities_and_containment(built):
    _, _, _, n, ents, edges = built
    assert ents["file:app/service.py"].type == "file" and ents["dir:app"].type == "directory"
    assert has(edges, Rel.CONTAINS, "dir:.", "dir:app") and has(edges, Rel.CONTAINS, "dir:app", "file:app/service.py")
    assert has(edges, Rel.CONTAINS, "file:app/service.py", "function:app/service.py:create_order")
    assert has(edges, Rel.CONTAINS, "class:app/repo.py:OrderRepository", "method:app/repo.py:OrderRepository.save")
    assert ents["file:tests/test_service.py"].meta["is_test"] and not ents["file:app/service.py"].meta["is_test"]
    assert len({e.id for e in n.entities}) == len(n.entities)


def test_imports(built):
    _, _, _, _, ents, edges = built
    assert has(edges, Rel.IMPORTS, "file:app/service.py", "file:app/repo.py")
    assert has(edges, Rel.IMPORTS, "file:app/service.py", "file:app/util.py")
    assert has(edges, Rel.IMPORTS, "file:app/service.py", "external:os")
    assert has(edges, Rel.IMPORTS, "file:app/api.py", "external:fastapi")
    assert has(edges, Rel.IMPORTS, "file:web/main.ts", "file:web/lib.ts")
    assert has(edges, Rel.IMPORTS, "file:web/main.ts", "external:react")
    assert ents["external:os"].type == "external_module"


def test_inheritance_and_calls(built):
    _, _, _, _, ents, edges = built
    assert has(edges, Rel.INHERITS, "class:app/repo.py:OrderRepository", "class:app/base.py:Base")
    c = "function:app/service.py:create_order"
    r = edges[(Rel.CALLS, c, "class:app/repo.py:OrderRepository")]
    assert r.meta["via"] == "import" and r.meta["confidence"] == "high"
    assert edges[(Rel.CALLS, c, "function:app/util.py:clean")].meta["via"] == "module_attr"
    assert edges[(Rel.CALLS, c, "function:app/service.py:helper")].meta["via"] == "same_file"
    assert edges[(Rel.CALLS, c, "method:app/repo.py:OrderRepository.save")].meta["via"] == "receiver_type"
    assert has(edges, Rel.CALLS, "method:app/repo.py:OrderRepository.save", "method:app/base.py:Base.ping")
    assert not any(t == Rel.CALLS and d.startswith("external") for t, _, d in edges)
    assert edges[(Rel.CALLS, c, "function:app/service.py:helper")].meta["evidence"][0] == {"file": "app/service.py", "line": 8}


def test_cross_modal_diagram_to_code(built):
    _, _, _, _, ents, edges = built
    readme = "file:README.md"
    assert edges[(Rel.REFERENCES_IMAGE, readme, "file:docs/arch.svg")].meta["heading"] == "Shop > Architecture"
    assert edges[(Rel.REFERENCES_IMAGE, readme, "file:docs/ui.png")].meta["alt"] == "Screenshot"
    dep = [(s, d) for (t, s, d) in edges if t == Rel.DEPICTS]
    assert all(s == "file:docs/arch.svg" for s, _ in dep) and dep, dep
    assert has(edges, Rel.MENTIONS, readme, "function:app/service.py:create_order")
    assert has(edges, Rel.MENTIONS, readme, "file:app/service.py")
    assert has(edges, Rel.MENTIONS, readme, "class:app/repo.py:OrderRepository")
    assert edges[(Rel.MENTIONS, readme, "class:app/repo.py:OrderRepository")].meta["confidence"] == "medium"


def test_sql_orm_and_api(built):
    _, _, _, _, ents, edges = built
    assert has(edges, Rel.FOREIGN_KEY, "table:db/schema.sql:orders", "table:db/schema.sql:users")
    assert has(edges, Rel.MAPS_TO, "class:app/models.py:Order", "table:db/schema.sql:orders")
    assert edges[(Rel.IMPLEMENTS, "function:app/api.py:make_item", "endpoint:openapi.yaml:POST /items")].meta["via"] == "operationId"
    assert edges[(Rel.IMPLEMENTS, "function:app/api.py:read_item", "endpoint:openapi.yaml:GET /items/{item_id}")].meta["via"] == "route"


def test_logs_and_tests_point_at_code(built):
    _, _, _, _, ents, edges = built
    ev = next(e.id for e in ents.values() if e.type == "log_event")
    r = edges[(Rel.FAILS_AT, ev, "function:app/service.py:create_order")]
    assert r.meta["code_line"] == 9 and r.meta["exception"] == "ValueError"
    tc = "test_case:reports/junit.xml:tests.test_service.TestService.test_create"
    assert has(edges, Rel.FAILS_AT, tc, "function:app/service.py:create_order")
    assert has(edges, Rel.RESULT_FOR, tc, "method:tests/test_service.py:TestService.test_create")


def test_chunks_and_status(built):
    mgr, rid, summary, n, ents, _ = built
    assert mgr.get_status(rid).state == State.NORMALIZED
    ids = [c.id for c in n.chunks]
    assert len(ids) == len(set(ids)) == summary["chunks"]
    fn = next(c for c in n.chunks if c.entity_id == "function:app/service.py:create_order")
    assert fn.search_text.startswith("app/service.py [python] | function create_order\n") and fn.text.startswith("def create_order")
    assert all(c.entity_id in ents for c in n.chunks)
    ep = next(c for c in n.chunks if c.kind == "api_endpoint" and c.title == "POST /items")
    assert ep.entity_id == "endpoint:openapi.yaml:POST /items"
    img = next(c for c in n.chunks if c.file == "docs/ui.png")
    assert "Referenced in README.md" in img.search_text
    assert summary["relationships_by_type"]["CALLS"] >= 5 and not summary["unresolved"].get("imports_unresolved")


def test_macro_image_resolved_by_suffix(tmp_path):
    z = tmp_path / "m.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("p/docs/docs/part.md", '# Part\n\nText\n\n{{ image("part/detail.png", "Part detail page") }}\n')
        zf.writestr("p/docs/docs/assets/images/part/detail.png", png_bytes(4, 4))
        zf.writestr("p/docs/docs/assets/images/other/detail.png", png_bytes(4, 4))
    mgr = RepositoryManager(tmp_path / "data")
    rid = mgr.ingest_zip(z, "m.zip").repo_id
    parse_repository(mgr, rid)
    normalize_repository(mgr, rid)
    n = load_normalized(mgr, rid)
    edge = next(r for r in n.relationships if r.type == Rel.REFERENCES_IMAGE)
    assert edge.dst == "file:docs/docs/assets/images/part/detail.png" and edge.meta["alt"] == "Part detail page"
    img = next(c for c in n.chunks if c.file.endswith("part/detail.png"))
    assert "Part detail page" in img.search_text
