from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from ..config import RepoLimits, data_dir
from .errors import InvalidRepositoryInput, RepositoryError, RepositoryNotFound
from .filters import (SNIFF_BYTES, classify, is_ignored_dir, language_for, looks_binary,
                      size_limit, skip_reason_for_name)
from .github import GitHubFetcher, parse_github_url
from .license_detect import detect_license
from .models import FileRecord, Manifest, SkipReason, SourceInfo, State, Status
from .zip_safe import safe_extract_zip

_REPO_ID_RE = re.compile(r"^[0-9a-f]{12}$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _atomic_write_json(path: Path, obj: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2))
    os.replace(tmp, path)


class RepositoryManager:
    def __init__(self, root: Optional[Path] = None, limits: Optional[RepoLimits] = None,
                 fetcher: Optional[GitHubFetcher] = None):
        self.root = Path(root) if root else data_dir()
        self.limits = limits or RepoLimits.from_env()
        self.fetcher = fetcher or GitHubFetcher(timeout_s=self.limits.clone_timeout_s)
        (self.root / "repos").mkdir(parents=True, exist_ok=True)

    def repo_dir(self, repo_id: str) -> Path:
        if not _REPO_ID_RE.match(repo_id or ""):
            raise RepositoryNotFound(f"Unknown repository id: {repo_id!r}")
        return self.root / "repos" / repo_id

    def source_dir(self, repo_id: str) -> Path:
        return self.repo_dir(repo_id) / "source"

    def init_repo(self) -> str:
        repo_id = uuid.uuid4().hex[:12]
        self.repo_dir(repo_id).mkdir(parents=True)
        self.set_status(repo_id, State.QUEUED, "Waiting to start.", created=True)
        return repo_id

    def set_status(self, repo_id: str, state: State, message: str = "", *, created: bool = False,
                    errors: Optional[list[str]] = None, warnings: Optional[list[str]] = None,
                    summary: Optional[dict] = None) -> None:
        path = self.repo_dir(repo_id) / "status.json"
        prev = Status.from_dict(json.loads(path.read_text())) if path.exists() else None
        st = Status(
            repo_id=repo_id, state=state, message=message,
            created_at=prev.created_at if prev else _now(), updated_at=_now(),
            errors=errors if errors is not None else (prev.errors if prev else []),
            warnings=warnings if warnings is not None else (prev.warnings if prev else []),
            summary=summary if summary is not None else (prev.summary if prev else {}),
        )
        _atomic_write_json(path, st.to_dict())

    def get_status(self, repo_id: str) -> Status:
        path = self.repo_dir(repo_id) / "status.json"
        if not path.exists():
            raise RepositoryNotFound(f"Unknown repository id: {repo_id!r}")
        return Status.from_dict(json.loads(path.read_text()))

    def get_manifest(self, repo_id: str) -> Manifest:
        path = self.repo_dir(repo_id) / "manifest.json"
        if not path.exists():
            raise RepositoryNotFound(f"No manifest yet for repository {repo_id!r}")
        return Manifest.from_dict(json.loads(path.read_text()))

    def ingest_zip(self, zip_path: Path, original_name: str = "upload.zip",
                   repo_id: Optional[str] = None) -> Manifest:
        if not original_name or len(original_name) > 255:
            raise InvalidRepositoryInput("Invalid archive file name.")

        def fetch(src: Path) -> tuple[SourceInfo, dict[str, int], list[str]]:
            digest = hashlib.sha256(Path(zip_path).read_bytes()).hexdigest()
            report = safe_extract_zip(Path(zip_path), src, self.limits)
            extra = {SkipReason.IGNORED_DIRECTORY.value: report.skipped_ignored,
                     SkipReason.SYMLINK.value: report.skipped_symlinks}
            source = SourceInfo(type="zip", archive_name=os.path.basename(original_name), archive_sha256=digest)
            return source, extra, report.warnings

        return self._ingest(repo_id, "Validating and extracting archive.", fetch)

    def ingest_github(self, url: str, ref: Optional[str] = None,
                      repo_id: Optional[str] = None) -> Manifest:
        target = parse_github_url(url, ref)

        def fetch(src: Path) -> tuple[SourceInfo, dict[str, int], list[str]]:
            commit, branch = self.fetcher.fetch(target, src)
            shutil.rmtree(src / ".git", ignore_errors=True)
            source = SourceInfo(type="github", url=target.web_url, ref=target.ref, branch=branch, commit=commit)
            return source, {}, []

        return self._ingest(repo_id, "Cloning repository from GitHub.", fetch)

    def _ingest(self, repo_id: Optional[str], fetch_message: str, fetch) -> Manifest:
        repo_id = repo_id or self.init_repo()
        src = self.source_dir(repo_id)
        try:
            self.set_status(repo_id, State.FETCHING, fetch_message)
            source, extra_skips, warnings = fetch(src)

            self.set_status(repo_id, State.FILTERING, "Filtering and classifying files.")
            manifest = self._build_manifest(repo_id, src, source)
            for reason, n in extra_skips.items():
                if n:
                    manifest.skipped_counts[reason] = manifest.skipped_counts.get(reason, 0) + n
            manifest.warnings.extend(warnings)
            if not manifest.files:
                raise InvalidRepositoryInput("No supported files were found in the repository.")

            _atomic_write_json(self.repo_dir(repo_id) / "manifest.json", manifest.to_dict())
            self.set_status(
                repo_id, State.REPOSITORY_READY,
                f"{len(manifest.files)} files ready for parsing.", warnings=manifest.warnings,
                summary={"files": len(manifest.files), "total_bytes": manifest.total_bytes,
                         "by_category": manifest.counts_by_category,
                         "skipped": manifest.skipped_counts,
                         "license_hint": manifest.source.license_spdx_hint,
                         "commit": manifest.source.commit})
            return manifest
        except RepositoryError as exc:
            shutil.rmtree(src, ignore_errors=True)
            self.set_status(repo_id, State.FAILED, "Ingestion failed.", errors=[str(exc)])
            raise
        except Exception as exc:
            shutil.rmtree(src, ignore_errors=True)
            self.set_status(repo_id, State.FAILED, "Ingestion failed.",
                             errors=[f"Internal error ({type(exc).__name__})."])
            raise

    def _build_manifest(self, repo_id: str, root: Path, source: SourceInfo) -> Manifest:
        lim = self.limits
        m = Manifest(repo_id=repo_id, source=source, ingested_at=_now())
        spdx, lic_file = detect_license(root)
        source.license_spdx_hint, source.license_file = spdx, lic_file

        def skip(rel: str, reason: SkipReason) -> None:
            m.skipped_counts[reason.value] = m.skipped_counts.get(reason.value, 0) + 1
            if len(m.skipped_examples) < lim.max_skipped_examples:
                m.skipped_examples.append({"path": rel, "reason": reason.value})

        stop = False
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            rel_dir = Path(dirpath).relative_to(root).as_posix()
            rel_dir = "" if rel_dir == "." else rel_dir
            kept = []
            for d in sorted(dirnames):
                full = Path(dirpath, d)
                rel = f"{rel_dir}/{d}".lstrip("/")
                if full.is_symlink():
                    skip(rel, SkipReason.SYMLINK)
                elif is_ignored_dir(d):
                    skip(rel, SkipReason.IGNORED_DIRECTORY)
                else:
                    kept.append(d)
            dirnames[:] = kept

            for name in sorted(filenames):
                rel = f"{rel_dir}/{name}".lstrip("/")
                full = Path(dirpath, name)
                if full.is_symlink():
                    skip(rel, SkipReason.SYMLINK); continue
                if (reason := skip_reason_for_name(name)):
                    skip(rel, reason); continue
                if len(m.files) >= lim.max_files:
                    skip(rel, SkipReason.FILE_LIMIT)
                    if not stop:
                        m.warnings.append(f"File limit ({lim.max_files}) reached; remaining files skipped.")
                        stop = True
                    continue
                try:
                    size = full.stat().st_size
                    with open(full, "rb") as fh:
                        head = fh.read(SNIFF_BYTES)
                except OSError:
                    skip(rel, SkipReason.UNREADABLE); continue
                category = classify(rel, head)
                if category is None:
                    skip(rel, SkipReason.UNSUPPORTED_TYPE); continue
                if size > size_limit(category, lim):
                    skip(rel, SkipReason.TOO_LARGE); continue
                is_text = category.value not in ("pdf", "image") or rel.lower().endswith(".svg")
                if is_text and looks_binary(head):
                    skip(rel, SkipReason.BINARY_CONTENT); continue
                try:
                    data = full.read_bytes()
                except OSError:
                    skip(rel, SkipReason.UNREADABLE); continue
                lines = (data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)) if is_text else None
                m.files.append(FileRecord(path=rel, category=category, language=language_for(name),
                                          size_bytes=size, sha256=hashlib.sha256(data).hexdigest(), lines=lines))
                m.total_bytes += size
                m.counts_by_category[category.value] = m.counts_by_category.get(category.value, 0) + 1
        return m
