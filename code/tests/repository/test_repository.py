import io
import stat
import zipfile

import pytest

from codesense.config import RepoLimits
from codesense.repository import (ArchiveError, InvalidRepositoryInput, LimitExceeded, RepositoryManager,
                                  RepositoryNotFound, State, UnsafeArchive)


def make_zip(path, entries, symlinks=()):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries.items():
            z.writestr(name, data)
        for name, target in symlinks:
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(info, target)
    return path


@pytest.fixture
def mgr(tmp_path):
    return RepositoryManager(tmp_path / "data")


GOOD = {
    "proj-main/README.md": "# Hi\n",
    "proj-main/LICENSE": "MIT License\n\nPermission is hereby granted, free of charge, to any person",
    "proj-main/app/main.py": "def f():\n    return 1\n",
    "proj-main/db/schema.sql": "CREATE TABLE t (id INT);\n",
    "proj-main/docs/arch.png": b"\x89PNG\r\n\x1a\n\x00\x00",
    "proj-main/openapi.yaml": "openapi: 3.0.0\ninfo: {}\n",
    "proj-main/config.yaml": "a: 1\n",
    "proj-main/logs/app.log": "ERROR boom\n",
    "proj-main/reports/junit.xml": "<testsuite tests='1'></testsuite>",
    "proj-main/node_modules/x/index.js": "x",
    "proj-main/.env": "SECRET=1",
    "proj-main/package-lock.json": "{}",
    "proj-main/app.min.js": "x",
    "proj-main/data.bin": b"\x00\x01",
}


def test_happy_path(mgr, tmp_path):
    m = mgr.ingest_zip(make_zip(tmp_path / "r.zip", GOOD), "r.zip")
    paths = {f.path: f for f in m.files}
    assert paths["app/main.py"].category.value == "source_code"
    assert paths["app/main.py"].lines == 2 and paths["app/main.py"].language == "python"
    assert paths["db/schema.sql"].category.value == "sql"
    assert paths["docs/arch.png"].category.value == "image"
    assert paths["openapi.yaml"].category.value == "api_spec"
    assert paths["config.yaml"].category.value == "doc_config"
    assert paths["logs/app.log"].category.value == "log"
    assert paths["reports/junit.xml"].category.value == "test_report"
    for bad in (".env", "package-lock.json", "app.min.js", "data.bin"):
        assert bad not in paths
    assert not any(p.startswith("node_modules") for p in paths)
    assert m.skipped_counts["secret_file"] == 1 and m.skipped_counts["ignored_directory"] >= 1
    assert m.source.license_spdx_hint == "MIT"
    assert m.source.archive_sha256
    st = mgr.get_status(m.repo_id)
    assert st.state == State.REPOSITORY_READY and st.summary["files"] == len(m.files)
    assert mgr.get_manifest(m.repo_id).files[0].path == m.files[0].path


@pytest.mark.parametrize("name", ["../evil.py", "a/../../evil.py", "/abs/evil.py", "C:/evil.py", "a\\..\\..\\evil.py"])
def test_path_traversal_rejected(mgr, tmp_path, name):
    z = make_zip(tmp_path / "t.zip", {"ok.py": "x", name: "boom"})
    with pytest.raises(UnsafeArchive):
        mgr.ingest_zip(z, "t.zip")
    assert not (tmp_path / "evil.py").exists()


def test_symlink_skipped(mgr, tmp_path):
    z = make_zip(tmp_path / "s.zip", {"a.py": "x"}, symlinks=[("link.py", "/etc/passwd")])
    m = mgr.ingest_zip(z, "s.zip")
    assert [f.path for f in m.files] == ["a.py"] and m.skipped_counts["symlink"] == 1


def test_zip_bomb_ratio(tmp_path):
    mgr = RepositoryManager(tmp_path / "d", RepoLimits(max_compression_ratio=50))
    z = make_zip(tmp_path / "b.zip", {"big.txt": "0" * 5_000_000})
    with pytest.raises(UnsafeArchive):
        mgr.ingest_zip(z, "b.zip")


def test_extracted_size_limit(tmp_path):
    mgr = RepositoryManager(tmp_path / "d", RepoLimits(max_extracted_bytes=1000))
    z = make_zip(tmp_path / "b.zip", {"a.txt": "x" * 2000})
    with pytest.raises(LimitExceeded):
        mgr.ingest_zip(z, "b.zip")


def test_upload_size_limit(tmp_path):
    mgr = RepositoryManager(tmp_path / "d", RepoLimits(max_zip_bytes=10))
    with pytest.raises(LimitExceeded):
        mgr.ingest_zip(make_zip(tmp_path / "b.zip", {"a.py": "x"}), "b.zip")


def test_not_a_zip_and_corrupt(mgr, tmp_path):
    p = tmp_path / "x.zip"
    p.write_bytes(b"not a zip at all")
    with pytest.raises(ArchiveError):
        mgr.ingest_zip(p, "x.zip")
    good = make_zip(tmp_path / "g.zip", {"a.py": "hello world" * 100}).read_bytes()
    p.write_bytes(good[:40] + b"\xff" * 20 + good[60:])
    with pytest.raises(ArchiveError):
        mgr.ingest_zip(p, "x.zip")


def test_too_many_entries(tmp_path):
    mgr = RepositoryManager(tmp_path / "d", RepoLimits(max_zip_entries=2))
    with pytest.raises(LimitExceeded):
        mgr.ingest_zip(make_zip(tmp_path / "z.zip", {f"{i}.py": "x" for i in range(5)}), "z.zip")


def test_no_supported_files_and_failed_status(mgr, tmp_path):
    rid = mgr.init_repo()
    with pytest.raises(InvalidRepositoryInput):
        mgr.ingest_zip(make_zip(tmp_path / "e.zip", {"a.exe": "x", "b.dll": "y"}), "e.zip", repo_id=rid)
    st = mgr.get_status(rid)
    assert st.state == State.FAILED and st.errors
    assert not mgr.source_dir(rid).exists()


def test_status_unknown_and_bad_ids(mgr):
    for bad in ("../etc", "zzzzzzzzzzzz", "", "abc"):
        with pytest.raises(RepositoryNotFound):
            mgr.get_status(bad)
    with pytest.raises(RepositoryNotFound):
        mgr.get_status("0" * 12)


def test_oversized_file_skipped(tmp_path):
    mgr = RepositoryManager(tmp_path / "d", RepoLimits(max_text_file_bytes=100))
    m = mgr.ingest_zip(make_zip(tmp_path / "z.zip", {"big.py": "x=1\n" * 100, "ok.py": "x=1\n"}), "z.zip")
    assert [f.path for f in m.files] == ["ok.py"] and m.skipped_counts["too_large"] == 1
