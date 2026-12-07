from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from .errors import FetchError, InvalidRepositoryInput, UnsupportedSource

_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_REF_RE = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_GITHUB_HOSTS = {"github.com", "www.github.com"}


@dataclass(frozen=True)
class GitHubTarget:
    owner: str
    repo: str
    ref: Optional[str] = None

    @property
    def clone_path(self) -> str:
        return f"{self.owner}/{self.repo}.git"

    @property
    def web_url(self) -> str:
        return f"https://github.com/{self.owner}/{self.repo}"


def validate_ref(ref: str) -> str:
    if (not _REF_RE.match(ref) or ref.startswith(("-", "/")) or ref.endswith(("/", ".lock"))
            or ".." in ref or "//" in ref):
        raise InvalidRepositoryInput(f"Invalid git ref: {ref!r}")
    return ref


def parse_github_url(url: str, ref: Optional[str] = None) -> GitHubTarget:
    if not isinstance(url, str) or not url.strip():
        raise InvalidRepositoryInput("Repository URL is required.")
    url = url.strip()
    if len(url) > 500 or any(c in url for c in " \t\r\n\x00\\"):
        raise InvalidRepositoryInput("Repository URL contains invalid characters.")
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise UnsupportedSource("Only https:// GitHub URLs are supported.")
    try:
        port = parts.port
    except ValueError as exc:
        raise InvalidRepositoryInput("Invalid port in URL.") from exc
    if parts.username or parts.password or port:
        raise UnsupportedSource("URLs with credentials or custom ports are not allowed.")
    if (parts.hostname or "").lower() not in _GITHUB_HOSTS:
        raise UnsupportedSource("Only public github.com repositories are supported.")
    if parts.query or parts.fragment:
        raise InvalidRepositoryInput("Repository URL must not contain a query or fragment.")

    segments = [s for s in parts.path.split("/") if s]
    if len(segments) < 2:
        raise InvalidRepositoryInput("URL must look like https://github.com/<owner>/<repo>.")
    owner, repo = segments[0], segments[1]
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not _OWNER_RE.match(owner) or not _REPO_RE.match(repo) or repo in {".", ".."}:
        raise InvalidRepositoryInput("Invalid GitHub owner or repository name.")

    url_ref = None
    if len(segments) > 2:
        if segments[2] == "tree" and len(segments) > 3:
            url_ref = "/".join(segments[3:])
        else:
            raise InvalidRepositoryInput("Only /<owner>/<repo> or /<owner>/<repo>/tree/<ref> URLs are supported.")
    chosen = ref or url_ref
    if chosen is not None:
        chosen = validate_ref(chosen)
    return GitHubTarget(owner, repo, chosen)


def _git_env() -> dict[str, str]:
    keys = ("PATH", "HOME", "LANG", "LC_ALL", "SSL_CERT_FILE", "http_proxy", "https_proxy",
            "HTTP_PROXY", "HTTPS_PROXY", "no_proxy", "NO_PROXY")
    env = {k: os.environ[k] for k in keys if k in os.environ}
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_ASKPASS": "/bin/true",
                "GIT_LFS_SKIP_SMUDGE": "1"})
    return env


class GitHubFetcher:

    def __init__(self, timeout_s: int = 300, base_url: str = "https://github.com",
                 allowed_protocol: str = "https"):
        self.timeout_s = timeout_s
        self.base_url = base_url.rstrip("/")
        self.allowed_protocol = allowed_protocol

    def _git(self, args: list[str], cwd: Optional[Path] = None) -> str:
        hardening = [
            "-c", "protocol.allow=never",
            "-c", f"protocol.{self.allowed_protocol}.allow=always",
            "-c", "core.hooksPath=/dev/null",
            "-c", "core.symlinks=false",
            "-c", "core.fsmonitor=false",
            "-c", "credential.helper=",
            "-c", "submodule.recurse=false",
        ]
        try:
            proc = subprocess.run(["git", *hardening, *args], cwd=cwd, env=_git_env(),
                                  capture_output=True, text=True, timeout=self.timeout_s)
        except subprocess.TimeoutExpired as exc:
            raise FetchError(f"git timed out after {self.timeout_s}s.") from exc
        except FileNotFoundError as exc:
            raise FetchError("git executable not found on the server.") from exc
        if proc.returncode != 0:
            raise FetchError(self._explain(proc.stderr))
        return proc.stdout.strip()

    @staticmethod
    def _explain(stderr: str) -> str:
        low = stderr.lower()
        if ("remote branch" in low and "not found" in low) or "couldn't find remote ref" in low:
            return "The requested branch, tag or commit does not exist in this repository."
        if "not found" in low or "could not read username" in low or "authentication failed" in low:
            return "Repository not found, or it is private. Only public repositories are supported."
        if "could not resolve host" in low or "unable to access" in low:
            return "Could not reach github.com (network error)."
        lines = stderr.strip().splitlines()
        return ("git failed: " + lines[-1][:300]) if lines else "git failed."

    def fetch(self, target: GitHubTarget, dest: Path) -> tuple[str, Optional[str]]:
        url = f"{self.base_url}/{target.clone_path}"
        try:
            if target.ref and _SHA_RE.match(target.ref):
                dest.mkdir(parents=True)
                self._git(["init", "--quiet"], cwd=dest)
                self._git(["fetch", "--quiet", "--depth", "1", "--no-tags", "--", url, target.ref.lower()], cwd=dest)
                self._git(["checkout", "--quiet", "--detach", "FETCH_HEAD"], cwd=dest)
            else:
                cmd = ["clone", "--quiet", "--depth", "1", "--single-branch", "--no-tags"]
                if target.ref:
                    cmd += ["--branch", target.ref]
                self._git([*cmd, "--", url, str(dest)])
            commit = self._git(["rev-parse", "HEAD"], cwd=dest)
            branch = self._git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=dest)
        except FetchError:
            shutil.rmtree(dest, ignore_errors=True)
            raise
        return commit, (None if branch == "HEAD" else branch)
