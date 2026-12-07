from __future__ import annotations

import enum
from dataclasses import asdict, dataclass, field
from typing import Any, Optional


class Category(str, enum.Enum):

    SOURCE_CODE = "source_code"
    DOC_CONFIG = "doc_config"
    PDF = "pdf"
    IMAGE = "image"
    API_SPEC = "api_spec"
    SQL = "sql"
    LOG = "log"
    TEST_REPORT = "test_report"


class SkipReason(str, enum.Enum):
    IGNORED_DIRECTORY = "ignored_directory"
    SYMLINK = "symlink"
    SECRET_FILE = "secret_file"
    GENERATED = "generated_or_minified"
    TOO_LARGE = "too_large"
    BINARY_CONTENT = "binary_content"
    UNSUPPORTED_TYPE = "unsupported_type"
    UNREADABLE = "unreadable"
    FILE_LIMIT = "file_limit_reached"


class State(str, enum.Enum):

    QUEUED = "queued"
    FETCHING = "fetching"
    FILTERING = "filtering"
    REPOSITORY_READY = "repository_ready"
    PARSING = "parsing"
    PARSED = "parsed"
    NORMALIZED = "normalized"
    INDEXING = "indexing"
    READY = "ready"
    FAILED = "failed"


@dataclass
class FileRecord:
    path: str
    category: Category
    language: Optional[str]
    size_bytes: int
    sha256: str
    lines: Optional[int] = None


@dataclass
class SourceInfo:
    type: str
    url: Optional[str] = None
    ref: Optional[str] = None
    branch: Optional[str] = None
    commit: Optional[str] = None
    archive_name: Optional[str] = None
    archive_sha256: Optional[str] = None
    license_spdx_hint: Optional[str] = None
    license_file: Optional[str] = None


@dataclass
class Manifest:
    repo_id: str
    source: SourceInfo
    ingested_at: str
    files: list[FileRecord] = field(default_factory=list)
    counts_by_category: dict[str, int] = field(default_factory=dict)
    skipped_counts: dict[str, int] = field(default_factory=dict)
    skipped_examples: list[dict[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    total_bytes: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Manifest":
        return cls(
            repo_id=d["repo_id"],
            source=SourceInfo(**d["source"]),
            ingested_at=d["ingested_at"],
            files=[FileRecord(**{**f, "category": Category(f["category"])}) for f in d["files"]],
            counts_by_category=d["counts_by_category"],
            skipped_counts=d["skipped_counts"],
            skipped_examples=d["skipped_examples"],
            warnings=d["warnings"],
            total_bytes=d["total_bytes"],
        )


@dataclass
class Status:

    repo_id: str
    state: State
    message: str = ""
    created_at: str = ""
    updated_at: str = ""
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["state"] = self.state.value
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Status":
        return cls(**{**d, "state": State(d["state"])})
