import hashlib
import math
import re
import zipfile

import pytest

from codesense.index import Filters, KnowledgeBase, tokenize
from codesense.normalize import Rel, normalize_repository
from codesense.parsing import parse_repository
from codesense.repository import RepositoryManager, State
from codesense.repository.errors import InvalidRepositoryInput

from ..normalize.test_normalize import FILES


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("idx")
    z = tmp / "r.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for name, data in FILES.items():
            zf.writestr(name, data)
    mgr = RepositoryManager(tmp / "data")
    rid = mgr.ingest_zip(z, "r.zip").repo_id
    parse_repository(mgr, rid)
    normalize_repository(mgr, rid)
    return mgr, rid


@pytest.fixture(scope="module")
def kb(env):
    return KnowledgeBase.build(*env)


def test_tokenizer_splits_identifiers():
    t = tokenize("createOrder create_order OrderRepository.save HTTPServer")
    assert {"createorder", "create", "order", "orderrepository", "repository", "save", "httpserver", "http", "server"} <= set(t)
    assert "the" not in tokenize("the order")


def test_build_sets_ready_and_caches(env, kb):
    mgr, rid = env
    assert mgr.get_status(rid).state == State.READY and kb.info["graph"]["nodes"] == len(kb.entities)
    assert kb.info["bm25_cached"] is False
    again = KnowledgeBase.build(mgr, rid)
    assert again.info["bm25_cached"] is True
    assert KnowledgeBase.build(mgr, rid, force=True).info["bm25_cached"] is False
    assert again.search_keyword("create order")[0].chunk.id == kb.search_keyword("create order")[0].chunk.id


def test_bm25_ranking_and_identifier_splitting(kb):
    top = kb.search_keyword("create order", k=3)[0]
    assert top.chunk.entity_id == "function:app/service.py:create_order" and top.source == "bm25"
    assert kb.search_keyword("OrderRepository")[0].chunk.entity_id == "class:app/repo.py:OrderRepository"
    assert kb.search_keyword("orderrepository save")[0].chunk.entity_id.endswith("OrderRepository.save")
    assert kb.search_keyword("zzzzqqqq nothing") == []
    scores = [h.score for h in kb.search_keyword("order", k=10)]
    assert scores == sorted(scores, reverse=True)


def test_metadata_filters(kb):
    only_docs = kb.search_keyword("order", k=20, filters=Filters(categories={"doc_config"}))
    assert only_docs and all(h.chunk.category == "doc_config" for h in only_docs)
    glob = kb.search_keyword("order", k=20, filters=Filters(file_glob="app/*"))
    assert glob and all(h.chunk.file.startswith("app/") for h in glob)
    no_tests = kb.search_keyword("test create", k=20, filters=Filters(include_tests=False))
    assert all(not h.chunk.file.startswith("tests/") for h in no_tests)
    with_tests = kb.search_keyword("test create", k=20)
    assert any(h.chunk.file.startswith("tests/") for h in with_tests)
    kinds = kb.search_keyword("order", k=20, filters=Filters(kinds={"api_endpoint"}, entity_types={"endpoint"}))
    assert all(h.chunk.kind == "api_endpoint" for h in kinds)
    assert kb.search_keyword("order", filters=Filters(languages={"python"}, categories={"image"})) == []


def test_graph_find_callers_impact_path(kb):
    g = kb.graph
    assert g.find("create_order", types=["function"])[0].id == "function:app/service.py:create_order"
    assert g.find("OrderRepository.save")[0].type == "method"
    clean = "function:app/util.py:clean"
    assert [c["id"] for c in g.callers(clean)] == ["function:app/service.py:create_order"]
    assert [c["id"] for c in g.callees("function:app/service.py:create_order") if c["via"]["confidence"] == "high"]
    imp = {h["id"]: h["depth"] for h in g.impact("method:app/base.py:Base.ping", depth=3, min_confidence="low")}
    assert imp["method:app/repo.py:OrderRepository.save"] == 1
    assert imp["function:app/service.py:create_order"] == 2
    assert "file:app/repo.py" in imp
    assert "external:os" not in imp
    assert "function:app/service.py:create_order" in {h["id"] for h in g.impact("class:app/repo.py:OrderRepository")}
    p = g.path("file:README.md", "function:app/service.py:create_order")
    assert p and [s["rel"] for s in p] == [None, Rel.MENTIONS]
    assert g.path("file:README.md", "file:no/such/file") is None
    cross = g.path("file:docs/arch.svg", "function:app/service.py:create_order", cutoff=6)
    assert cross and cross[1]["rel"] == Rel.REFERENCES_IMAGE
    assert g.neighbors("function:app/service.py:create_order", [Rel.CALLS], "out", min_confidence="high")


def test_entity_chunks_and_snippets(kb):
    fn = "function:app/service.py:create_order"
    assert [c.text.split("(")[0] for c in kb.chunks_for_entity(fn)] == ["def create_order"]
    assert kb.snippet("app/util.py", 1, 2) == "def clean(o):\n    return o"
    for bad in (("app/util.py", 1, 99), ("app/util.py", 0, 1), ("../etc/passwd", 1, 1), ("nope.py", 1, 1)):
        with pytest.raises(InvalidRepositoryInput):
            kb.snippet(*bad)


class FakeEmbedder:
    name = "fake-bow-64"
    calls = 0

    def _vec(self, text):
        v = [0.0] * 64
        for tok in tokenize(text):
            v[int(hashlib.md5(tok.encode()).hexdigest(), 16) % 64] += 1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]

    def embed(self, texts):
        FakeEmbedder.calls += len(texts)
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        return self._vec(text)


def test_vector_index_sync_skips_cached_and_filters(env):
    pytest.importorskip("chromadb")
    mgr, rid = env
    FakeEmbedder.calls = 0
    kb1 = KnowledgeBase.build(mgr, rid, embedder=FakeEmbedder(), force=True)
    first = kb1.info["vector"]
    assert first["added"] == len(kb1.chunks) and first["skipped"] == 0 and FakeEmbedder.calls == first["added"]
    kb2 = KnowledgeBase.build(mgr, rid, embedder=FakeEmbedder())
    assert kb2.info["vector"]["added"] == 0 and kb2.info["vector"]["skipped"] == len(kb2.chunks)
    assert FakeEmbedder.calls == first["added"]
    hits = kb2.search_vector("create_order function", k=5)
    assert hits and hits[0].source == "vector" and all(-1.0 <= h.score <= 1.0001 for h in hits)
    assert any(h.chunk.entity_id == "function:app/service.py:create_order" for h in hits)
    assert [h.score for h in hits] == sorted((h.score for h in hits), reverse=True)
    only_sql = kb2.search_vector("users orders table", k=5, filters=Filters(categories={"sql"}))
    assert only_sql and all(h.chunk.category == "sql" for h in only_sql)


def test_vector_disabled_without_embedder(kb):
    assert kb.vector is None and kb.search_vector("anything") == [] and kb.stats()["vector_enabled"] is False
