from __future__ import annotations

import fnmatch
import re
from pathlib import PurePosixPath
from typing import Optional

from .models import Category, SkipReason

IGNORED_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", "bower_components", "venv", ".venv", "env",
    "virtualenv", "__pycache__", "site-packages", "dist", "build", ".tox", ".nox",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".idea", ".vscode", ".next", ".nuxt",
    ".gradle", ".cache", "coverage", "htmlcov", "vendor", "__MACOSX",
})
IGNORED_DIR_PATTERNS = ("*.egg-info", "*.dist-info")

GENERATED_NAMES = frozenset({
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Pipfile.lock",
    "composer.lock", "Cargo.lock", "Gemfile.lock", "go.sum", ".DS_Store",
})
GENERATED_SUFFIXES = (".min.js", ".min.css", ".map", ".pyc", ".pyo")

SECRET_PATTERNS = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "id_rsa", "id_dsa",
    "id_ecdsa", "id_ed25519", ".npmrc", ".pypirc", ".netrc", "credentials", "*.keystore",
)
SECRET_ALLOWED = frozenset({".env.example", ".env.sample", ".env.template"})

SOURCE_LANGUAGES = {
    ".py": "python", ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
    ".cjs": "javascript", ".ts": "typescript", ".tsx": "typescript", ".java": "java",
    ".go": "go", ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".hpp": "cpp", ".c": "c",
    ".h": "c", ".cs": "csharp", ".php": "php", ".rb": "ruby", ".rs": "rust",
    ".kt": "kotlin", ".swift": "swift", ".sh": "shell", ".bash": "shell",
}
DOC_EXTS = frozenset({".md", ".txt", ".rst", ".yaml", ".yml", ".toml", ".ini", ".json", ".cfg", ".conf"})
IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif"})
DOC_NAMES = frozenset({
    "README", "LICENSE", "LICENCE", "COPYING", "NOTICE", "AUTHORS", "CHANGELOG",
    "CONTRIBUTING", "Dockerfile", "Makefile", "Procfile", "CODEOWNERS", "Pipfile",
})

_OPENAPI_RE = re.compile(r"""^\s*["']?(openapi|swagger)["']?\s*:""", re.MULTILINE)
_TEST_REPORT_NAME_RE = re.compile(r"(junit|test[-_ ]?(report|result)s?|pytest|surefire|nosetests|coverage)", re.I)
_LOG_DIR_NAMES = frozenset({"log", "logs"})
SNIFF_BYTES = 8192


def is_ignored_dir(name: str) -> bool:
    return name in IGNORED_DIRS or any(fnmatch.fnmatch(name, p) for p in IGNORED_DIR_PATTERNS)


def path_has_ignored_dir(posix_path: str) -> bool:
    parts = PurePosixPath(posix_path).parts[:-1]
    return any(is_ignored_dir(p) for p in parts)


def is_secret_file(name: str) -> bool:
    if name in SECRET_ALLOWED:
        return False
    return any(fnmatch.fnmatch(name, p) for p in SECRET_PATTERNS)


def is_generated(name: str) -> bool:
    return name in GENERATED_NAMES or name.endswith(GENERATED_SUFFIXES)


def looks_binary(head: bytes) -> bool:
    return b"\x00" in head


def size_limit(category: Category, limits) -> int:
    if category == Category.IMAGE:
        return limits.max_image_bytes
    if category == Category.PDF:
        return limits.max_pdf_bytes
    return limits.max_text_file_bytes


def language_for(name: str) -> Optional[str]:
    return SOURCE_LANGUAGES.get(PurePosixPath(name).suffix.lower())


def classify(posix_path: str, head: bytes = b"") -> Optional[Category]:
    p = PurePosixPath(posix_path)
    name, ext = p.name, p.suffix.lower()
    dir_names = {d.lower() for d in p.parts[:-1]}
    text = head[:SNIFF_BYTES].decode("utf-8", errors="ignore")

    if ext in IMAGE_EXTS:
        return Category.IMAGE
    if ext == ".pdf":
        return Category.PDF
    if ext == ".sql":
        return Category.SQL
    if ext in SOURCE_LANGUAGES:
        return Category.SOURCE_CODE

    if ext in {".json", ".yaml", ".yml"} and _OPENAPI_RE.search(text):
        return Category.API_SPEC
    if ext == ".xml":
        return Category.TEST_REPORT if ("<testsuite" in text or "<testsuites" in text) else None
    if ext in {".html", ".htm"}:
        return Category.TEST_REPORT if _TEST_REPORT_NAME_RE.search(name) else None
    if ext == ".json" and _TEST_REPORT_NAME_RE.search(name):
        return Category.TEST_REPORT
    if ext == ".log":
        return Category.LOG
    if ext in {".txt", ".json"} and (dir_names & _LOG_DIR_NAMES or re.search(r"(^|[._-])logs?([._-]|$)", name, re.I)):
        return Category.LOG

    if ext in DOC_EXTS or name in DOC_NAMES or name.split(".")[0] in DOC_NAMES or name in SECRET_ALLOWED:
        return Category.DOC_CONFIG
    return None


def skip_reason_for_name(name: str) -> Optional[SkipReason]:
    if is_secret_file(name):
        return SkipReason.SECRET_FILE
    if is_generated(name):
        return SkipReason.GENERATED
    return None
