from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

MB = 1024 * 1024
CODE_ROOT = Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    return Path(os.environ.get("CODESENSE_DATA_DIR", CODE_ROOT / "data")).resolve()


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc
    if value <= 0:
        raise ValueError(f"{name} must be positive, got {value}")
    return value


@dataclass(frozen=True)
class RepoLimits:

    max_zip_bytes: int = 100 * MB
    max_zip_entries: int = 50_000
    max_extracted_bytes: int = 500 * MB
    max_compression_ratio: int = 200
    max_text_file_bytes: int = 2 * MB
    max_image_bytes: int = 10 * MB
    max_pdf_bytes: int = 25 * MB
    max_files: int = 20_000
    clone_timeout_s: int = 300
    max_skipped_examples: int = 200

    @classmethod
    def from_env(cls) -> "RepoLimits":
        d = cls()
        return cls(
            max_zip_bytes=_env_int("CODESENSE_MAX_ZIP_MB", d.max_zip_bytes // MB) * MB,
            max_zip_entries=_env_int("CODESENSE_MAX_ZIP_ENTRIES", d.max_zip_entries),
            max_extracted_bytes=_env_int("CODESENSE_MAX_EXTRACTED_MB", d.max_extracted_bytes // MB) * MB,
            max_compression_ratio=_env_int("CODESENSE_MAX_COMPRESSION_RATIO", d.max_compression_ratio),
            max_text_file_bytes=_env_int("CODESENSE_MAX_TEXT_FILE_MB", d.max_text_file_bytes // MB) * MB,
            max_image_bytes=_env_int("CODESENSE_MAX_IMAGE_MB", d.max_image_bytes // MB) * MB,
            max_pdf_bytes=_env_int("CODESENSE_MAX_PDF_MB", d.max_pdf_bytes // MB) * MB,
            max_files=_env_int("CODESENSE_MAX_FILES", d.max_files),
            clone_timeout_s=_env_int("CODESENSE_CLONE_TIMEOUT_S", d.clone_timeout_s),
            max_skipped_examples=d.max_skipped_examples,
        )
