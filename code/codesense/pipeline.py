from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Optional

from .index import KnowledgeBase
from .normalize import normalize_repository
from .parsing import parse_repository
from .repository import RepositoryError, RepositoryManager, State


def make_embedder():
    if os.environ.get("CODESENSE_VECTORS", "off").lower() not in ("on", "1", "true", "yes"):
        return None
    from .index import SentenceTransformerEmbedder
    return SentenceTransformerEmbedder(os.environ.get("CODESENSE_EMBED_MODEL", "BAAI/bge-small-en-v1.5"))


def process_repository(manager: RepositoryManager, repo_id: str, embedder=None) -> KnowledgeBase:
    try:
        parse_repository(manager, repo_id)
        normalize_repository(manager, repo_id)
        return KnowledgeBase.build(manager, repo_id, embedder=embedder)
    except Exception as exc:
        manager.set_status(repo_id, State.FAILED, "Processing failed.", errors=[f"{type(exc).__name__}: {str(exc)[:200]}"])
        raise


def ingest_github(manager: RepositoryManager, url: str, ref: Optional[str] = None, repo_id: Optional[str] = None,
                  embedder=None) -> KnowledgeBase:
    repo_id = repo_id or manager.init_repo()
    manager.ingest_github(url, ref, repo_id=repo_id)
    return process_repository(manager, repo_id, embedder)


def ingest_zip(manager: RepositoryManager, zip_path: Path, name: str, repo_id: Optional[str] = None,
               embedder=None) -> KnowledgeBase:
    repo_id = repo_id or manager.init_repo()
    manager.ingest_zip(zip_path, name, repo_id=repo_id)
    return process_repository(manager, repo_id, embedder)


def main() -> None:
    ap = argparse.ArgumentParser(prog="codesense.pipeline", description="Ingest a repository and build its indexes.")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--github", help="public GitHub URL (optionally .../tree/<ref>)")
    src.add_argument("--zip", type=Path, help="repository ZIP archive")
    ap.add_argument("--ref", help="branch, tag or full commit SHA (with --github)")
    ap.add_argument("--vectors", action="store_true", help="also build the ChromaDB vector index")
    args = ap.parse_args()
    if args.vectors:
        os.environ["CODESENSE_VECTORS"] = "on"
    mgr = RepositoryManager()
    try:
        kb = (ingest_github(mgr, args.github, args.ref, embedder=make_embedder()) if args.github
              else ingest_zip(mgr, args.zip, args.zip.name, embedder=make_embedder()))
    except RepositoryError as exc:
        raise SystemExit(f"ingestion failed: {exc}")
    print(json.dumps({"repo_id": kb.repo_id, "state": mgr.get_status(kb.repo_id).state.value, **kb.stats()}, indent=2))


if __name__ == "__main__":
    main()
