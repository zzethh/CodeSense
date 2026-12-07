import os
import subprocess

import pytest

from codesense.repository import (FetchError, InvalidRepositoryInput, RepositoryManager, State,
                                  UnsupportedSource)
from codesense.repository.github import GitHubFetcher, parse_github_url

GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def remote(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    git("init", "-q", "-b", "main", cwd=work)
    (work / "README.md").write_text("# demo\n")
    (work / "app.py").write_text("def f():\n    return 1\n")
    (work / "node_modules").mkdir()
    (work / "node_modules" / "x.js").write_text("x")
    os.symlink("/etc/passwd", work / "leak.txt")
    git("add", "-A", cwd=work)
    git("commit", "-qm", "one", cwd=work)
    first = git("rev-parse", "HEAD", cwd=work)
    git("checkout", "-q", "-b", "dev", cwd=work)
    (work / "dev.py").write_text("y = 2\n")
    git("add", "-A", cwd=work)
    git("commit", "-qm", "two", cwd=work)
    git("checkout", "-q", "main", cwd=work)
    bare = tmp_path / "remotes" / "acme" / "demo.git"
    bare.parent.mkdir(parents=True)
    git("clone", "-q", "--bare", str(work), str(bare), cwd=tmp_path)
    return {"base": f"file://{tmp_path / 'remotes'}", "first": first}


@pytest.fixture
def mgr(tmp_path, remote):
    return RepositoryManager(tmp_path / "data",
                             fetcher=GitHubFetcher(base_url=remote["base"], allowed_protocol="file"))


URL = "https://github.com/acme/demo"


def test_clone_default_branch(mgr):
    m = mgr.ingest_github(URL)
    paths = {f.path for f in m.files}
    assert {"README.md", "app.py"} <= paths and "dev.py" not in paths
    assert not any("node_modules" in p for p in paths)
    assert len(m.source.commit) == 40 and m.source.branch == "main"
    assert m.source.url == URL and m.source.type == "github"
    assert not (mgr.source_dir(m.repo_id) / ".git").exists()
    st = mgr.get_status(m.repo_id)
    assert st.state == State.REPOSITORY_READY and st.summary["commit"] == m.source.commit


def test_clone_branch_via_ref_and_tree_url(mgr):
    assert "dev.py" in {f.path for f in mgr.ingest_github(URL, ref="dev").files}
    assert "dev.py" in {f.path for f in mgr.ingest_github(URL + "/tree/dev").files}


def test_clone_pinned_commit(mgr, remote):
    m = mgr.ingest_github(URL, ref=remote["first"])
    assert m.source.commit == remote["first"] and m.source.branch is None


def test_symlink_not_followed(mgr, tmp_path):
    m = mgr.ingest_github(URL)
    for f in m.files:
        assert "root:" not in (mgr.source_dir(m.repo_id) / f.path).read_text(errors="ignore")


def test_missing_repo_and_ref_fail_cleanly(mgr):
    rid = mgr.init_repo()
    with pytest.raises(FetchError):
        mgr.ingest_github("https://github.com/acme/nope", repo_id=rid)
    st = mgr.get_status(rid)
    assert st.state == State.FAILED and st.errors and not mgr.source_dir(rid).exists()
    with pytest.raises(FetchError, match="does not exist"):
        mgr.ingest_github(URL, ref="no-such-branch")


@pytest.mark.parametrize("url,exc", [
    ("http://github.com/a/b", UnsupportedSource),
    ("https://gitlab.com/a/b", UnsupportedSource),
    ("https://user:pw@github.com/a/b", UnsupportedSource),
    ("https://github.com:8443/a/b", UnsupportedSource),
    ("https://github.com.evil.com/a/b", UnsupportedSource),
    ("file:///etc", UnsupportedSource),
    ("ssh://git@github.com/a/b", UnsupportedSource),
    ("https://github.com/a", InvalidRepositoryInput),
    ("https://github.com/a/b?x=1", InvalidRepositoryInput),
    ("https://github.com/a/b/issues/1", InvalidRepositoryInput),
    ("https://github.com/-bad/b", InvalidRepositoryInput),
    ("https://github.com/a/..", InvalidRepositoryInput),
    ("https://github.com/a/b c", InvalidRepositoryInput),
    ("", InvalidRepositoryInput),
])
def test_bad_urls(url, exc):
    with pytest.raises(exc):
        parse_github_url(url)


@pytest.mark.parametrize("ref", ["--upload-pack=evil", "-x", "a..b", "a b", "x;rm", "/abs", "a.lock"])
def test_bad_refs(ref):
    with pytest.raises(InvalidRepositoryInput):
        parse_github_url(URL, ref)


def test_url_forms():
    assert parse_github_url("https://github.com/a/b.git/").repo == "b"
    t = parse_github_url("https://www.github.com/a/b/tree/feat/x")
    assert (t.owner, t.repo, t.ref) == ("a", "b", "feat/x")


def test_bad_url_reserves_no_repo(mgr, tmp_path):
    with pytest.raises(UnsupportedSource):
        mgr.ingest_github("http://github.com/a/b")
    assert list((tmp_path / "data" / "repos").iterdir()) == []
