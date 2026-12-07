import zipfile

from codesense.parsing import load_parsed, parse_repository
from codesense.repository import RepositoryManager, State

from .test_media import png_bytes

FILES = {
    "proj/README.md": "# Shop\n\n## Architecture\n\n![Architecture](docs/arch.png)\n\nThe OrderService calls the repo.\n",
    "proj/docs/arch.png": png_bytes(8, 8),
    "proj/app/orders.py": "from .repo import save\n\ndef create_order(o):\n    return save(o)\n",
    "proj/app/repo.py": "def save(o):\n    return o\n",
    "proj/app/broken.py": "def oops(:\n",
    "proj/db/schema.sql": "CREATE TABLE t (id INT);\n",
    "proj/logs/app.log": "2024-05-01 10:00:00 ERROR boom\n",
    "proj/web/app.js": "export function go() { return 1; }\n",
}


def build(tmp_path):
    z = tmp_path / "r.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for name, data in FILES.items():
            zf.writestr(name, data)
    mgr = RepositoryManager(tmp_path / "data")
    m = mgr.ingest_zip(z, "r.zip")
    return mgr, m.repo_id


def test_pipeline_end_to_end(tmp_path):
    mgr, rid = build(tmp_path)
    summary = parse_repository(mgr, rid)
    st = mgr.get_status(rid)
    assert st.state == State.PARSED and st.summary["parsing"]["chunks"] == summary["chunks"]
    assert summary["files"] == 8 and summary["files_with_errors"] == 1
    assert any("broken.py" in w for w in st.warnings)
    parsed = {pf.path: pf for pf in load_parsed(mgr, rid)}
    assert parsed["app/broken.py"].error and parsed["app/broken.py"].chunks
    assert {s.name for s in parsed["app/orders.py"].symbols} == {"create_order"}
    ids = [c.id for pf in parsed.values() for c in pf.chunks]
    assert len(ids) == len(set(ids)) and "app/orders.py::0" in ids


def test_roundtrip_serialization(tmp_path):
    mgr, rid = build(tmp_path)
    parse_repository(mgr, rid)
    first = next(iter(load_parsed(mgr, rid)))
    assert first.to_dict() == type(first).from_dict(first.to_dict()).to_dict()
