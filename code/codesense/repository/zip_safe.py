from __future__ import annotations

import stat
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from ..config import RepoLimits
from .errors import ArchiveError, LimitExceeded, UnsafeArchive
from .filters import path_has_ignored_dir

_CHUNK = 64 * 1024
_RATIO_MIN_BYTES = 1024 * 1024


@dataclass
class ExtractReport:
    extracted_files: int = 0
    extracted_bytes: int = 0
    skipped_ignored: int = 0
    skipped_symlinks: int = 0
    stripped_prefix: str = ""
    warnings: list[str] = field(default_factory=list)


def normalize_member_name(name: str) -> PurePosixPath:
    if "\x00" in name:
        raise UnsafeArchive(f"Archive entry has a NUL byte in its name: {name!r}")
    name = name.replace("\\", "/")
    if name.startswith("/") or (len(name) >= 2 and name[1] == ":" and name[0].isalpha()):
        raise UnsafeArchive(f"Archive entry has an absolute path: {name!r}")
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise UnsafeArchive(f"Archive entry escapes the extraction directory: {name!r}")
    if not parts:
        raise UnsafeArchive(f"Archive entry has an empty name: {name!r}")
    return PurePosixPath(*parts)


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    return stat.S_ISLNK(info.external_attr >> 16)


def _is_special(info: zipfile.ZipInfo) -> bool:
    fmt = stat.S_IFMT(info.external_attr >> 16)
    return fmt != 0 and fmt not in (stat.S_IFREG, stat.S_IFDIR, stat.S_IFLNK)


def safe_extract_zip(zip_path: Path, dest: Path, limits: RepoLimits) -> ExtractReport:
    zip_path = Path(zip_path)
    try:
        size = zip_path.stat().st_size
    except OSError as exc:
        raise ArchiveError(f"Cannot read uploaded archive: {exc.strerror}") from exc
    if size == 0:
        raise ArchiveError("Uploaded archive is empty.")
    if size > limits.max_zip_bytes:
        raise LimitExceeded(f"Archive is {size} bytes; the limit is {limits.max_zip_bytes}.")
    if not zipfile.is_zipfile(zip_path):
        raise ArchiveError("File is not a valid ZIP archive.")

    report = ExtractReport()
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
            if len(infos) > limits.max_zip_entries:
                raise LimitExceeded(f"Archive has {len(infos)} entries; the limit is {limits.max_zip_entries}.")

            plan: list[tuple[zipfile.ZipInfo, PurePosixPath]] = []
            seen: set[str] = set()
            declared_total = 0
            for info in infos:
                rel = normalize_member_name(info.filename)
                if info.flag_bits & 0x1:
                    raise ArchiveError(f"Archive contains an encrypted entry: {info.filename!r}")
                if info.is_dir():
                    continue
                if _is_symlink(info):
                    report.skipped_symlinks += 1
                    continue
                if _is_special(info):
                    report.warnings.append(f"Skipped special file entry: {info.filename!r}")
                    continue
                if path_has_ignored_dir(rel.as_posix()):
                    report.skipped_ignored += 1
                    continue
                key = rel.as_posix()
                if key in seen:
                    raise UnsafeArchive(f"Archive contains duplicate entries for {key!r}")
                seen.add(key)
                if (info.file_size > _RATIO_MIN_BYTES and info.compress_size > 0
                        and info.file_size / info.compress_size > limits.max_compression_ratio):
                    raise UnsafeArchive(f"Entry {key!r} has a suspicious compression ratio (possible zip bomb).")
                declared_total += info.file_size
                if declared_total > limits.max_extracted_bytes:
                    raise LimitExceeded(
                        f"Archive expands beyond {limits.max_extracted_bytes} bytes; refusing to extract.")
                plan.append((info, rel))

            if not plan:
                raise ArchiveError("Archive contains no extractable files.")

            prefix = ""
            tops = {rel.parts[0] for _, rel in plan}
            if len(tops) == 1 and all(len(rel.parts) >= 2 for _, rel in plan):
                prefix = next(iter(tops))
                report.stripped_prefix = prefix

            dest.mkdir(parents=True, exist_ok=False)
            root = dest.resolve()
            for info, rel in plan:
                parts = rel.parts[1:] if prefix else rel.parts
                target = root.joinpath(*parts)
                if root not in target.resolve().parents:
                    raise UnsafeArchive(f"Archive entry escapes the extraction directory: {info.filename!r}")
                target.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                with zf.open(info) as src, open(target, "wb") as out:
                    while chunk := src.read(_CHUNK):
                        written += len(chunk)
                        report.extracted_bytes += len(chunk)
                        if written > info.file_size or report.extracted_bytes > limits.max_extracted_bytes:
                            raise UnsafeArchive(
                                f"Entry {rel.as_posix()!r} is larger than its declared size (possible zip bomb).")
                        out.write(chunk)
                report.extracted_files += 1
    except (zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, RuntimeError, EOFError) as exc:
        raise ArchiveError(f"Archive is corrupt or uses an unsupported feature: {exc}") from exc
    return report
