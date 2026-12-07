from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Optional

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Path as PathParam, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError

from ..agent.analysis import Analyzer
from ..agent.llm import get_llm
from ..agent.memory import ConversationStore, converse, refresh_summary, user_hash
from ..agent.testgen import TestGenerator
from ..agent.workflow import AgentRunner
from ..config import RepoLimits, data_dir
from ..index import KnowledgeBase
from ..pipeline import ingest_github, ingest_zip, make_embedder
from ..repository import RepositoryError, RepositoryManager, State
from ..repository.github import parse_github_url
from .auth import AuthError, AuthService
from .ratelimit import RateLimiter
from .schemas import (AnalyzeRequest, AnalyzeResponse, ChatRequest, ChatResponse, ConversationDetail, ConversationInfo,
                      Credentials, FileSnippet,
                      GenerateTestsRequest, GenerateTestsResponse, IngestRequest, IngestResponse, TokenResponse,
                      UserInfo)

log = logging.getLogger("codesense.api")
_IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
                ".gif": "image/gif", ".svg": "image/svg+xml"}
MAX_VIEW_LINES = 400


class Services:

    def __init__(self, manager: RepositoryManager, llm, trace_dir: Path):
        self.manager, self.llm, self.trace_dir = manager, llm, trace_dir
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[AgentRunner, Analyzer, TestGenerator]] = {}
        self._embedder = None

    def get(self, repo_id: str):
        with self._lock:
            if repo_id not in self._cache:
                if os.environ.get("CODESENSE_VECTORS", "off").lower() in ("on", "1", "true") and self._embedder is None:
                    self._embedder = make_embedder()
                kb = KnowledgeBase.build(self.manager, repo_id, embedder=self._embedder)
                self._cache[repo_id] = (AgentRunner(kb, self.llm, self.trace_dir), Analyzer(kb, self.llm, self.trace_dir),
                                        TestGenerator(kb, self.llm))
            return self._cache[repo_id]


def create_app(root: Optional[Path] = None, llm=None, auth: Optional[AuthService] = None,
               limits: Optional[RepoLimits] = None, rate_limits: Optional[dict] = None) -> FastAPI:
    root = Path(root) if root else data_dir()
    manager = RepositoryManager(root, limits)
    auth = auth or AuthService(root / "users.db")
    services = Services(manager, llm if llm is not None else get_llm(), root / "traces")
    store = ConversationStore(root / "chats.db")
    limiter = RateLimiter(rate_limits)
    bearer = HTTPBearer(auto_error=False)
    app = FastAPI(title="CodeSense API", version="0.1.0",
                  description="Multimodal agentic RAG assistant for software repositories. "
                              "Authenticate with /api/auth/login, then use the bearer token.")

    @app.exception_handler(RepositoryError)
    async def repo_error(_: Request, exc: RepositoryError):
        return JSONResponse(status_code=exc.http_status, content={"detail": str(exc)})

    @app.exception_handler(AuthError)
    async def auth_error(_: Request, exc: AuthError):
        return JSONResponse(status_code=exc.status, content={"detail": str(exc)},
                            headers={"WWW-Authenticate": "Bearer"} if exc.status == 401 else None)

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception):
        log.exception("unhandled error")
        return JSONResponse(status_code=500, content={"detail": "Internal server error."})

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    def current(cred: Optional[HTTPAuthorizationCredentials] = Depends(bearer)) -> dict:
        if cred is None:
            raise AuthError("Not authenticated.")
        return auth.decode(cred.credentials)

    def throttle(name: str):
        def dependency(user: dict = Depends(current)) -> dict:
            wait = limiter.check(name, user["sub"])
            if wait is not None:
                raise HTTPException(429, f"Rate limit reached for {name} requests. Try again in {wait} s.",
                                    headers={"Retry-After": str(wait)})
            return user
        return dependency

    def owner_file(repo_id: str) -> Path:
        return manager.repo_dir(repo_id) / "owner.json"

    def own(repo_id: str, user: dict) -> None:
        try:
            data = json.loads(owner_file(repo_id).read_text())
        except (OSError, ValueError, RepositoryError):
            raise HTTPException(404, "Repository not found.")
        if data.get("owner") != user["sub"]:
            raise HTTPException(404, "Repository not found.")

    def ready(repo_id: str, user: dict) -> None:
        own(repo_id, user)
        st = manager.get_status(repo_id)
        if st.state != State.READY:
            raise HTTPException(409, f"Repository is not ready (state: {st.state.value}). {'; '.join(st.errors)}".strip())

    def new_repo(user: dict) -> str:
        repo_id = manager.init_repo()
        owner_file(repo_id).write_text(json.dumps({"owner": user["sub"]}))
        return repo_id

    @app.get("/api/health", tags=["system"])
    def health():
        llm_name = services.llm.name
        return {"status": "ok", "llm": llm_name, "vectors": os.environ.get("CODESENSE_VECTORS", "off")}

    @app.post("/api/auth/register", status_code=201, response_model=UserInfo, tags=["auth"])
    def register(body: Credentials, request: Request):
        wait = limiter.check("register", request.client.host if request.client else "unknown")
        if wait is not None:
            raise HTTPException(429, f"Too many registrations from this address. Try again in {wait} s.",
                                headers={"Retry-After": str(wait)})
        auth.register(body.username, body.password)
        return UserInfo(username=body.username.lower())

    @app.post("/api/auth/login", response_model=TokenResponse, tags=["auth"])
    def login(body: Credentials):
        user = auth.authenticate(body.username, body.password)
        token, ttl = auth.issue_token(user)
        return TokenResponse(access_token=token, expires_in=ttl)

    @app.post("/api/auth/logout", tags=["auth"])
    def logout(user: dict = Depends(current)):
        auth.revoke(user)
        return {"status": "logged_out"}

    @app.get("/api/auth/me", response_model=UserInfo, tags=["auth"])
    def me(user: dict = Depends(current)):
        return UserInfo(username=user["sub"])

    @app.post("/api/repository/ingest", status_code=202, response_model=IngestResponse, tags=["repository"],
              openapi_extra={"requestBody": {"content": {
                  "application/json": {"schema": IngestRequest.model_json_schema()},
                  "multipart/form-data": {"schema": {"type": "object", "properties": {"file": {"type": "string", "format": "binary"}}}}}}})
    async def ingest(request: Request, background: BackgroundTasks, user: dict = Depends(throttle("ingest"))):
        ctype = request.headers.get("content-type", "")
        if ctype.startswith("multipart/form-data"):
            form = await request.form()
            upload = form.get("file")
            if upload is None or not hasattr(upload, "read"):
                raise HTTPException(422, "Multipart field 'file' (a .zip) is required.")
            tmp_dir = root / "tmp"
            tmp_dir.mkdir(exist_ok=True)
            repo_id = new_repo(user)
            tmp = tmp_dir / f"{repo_id}.zip"
            size = 0
            try:
                with open(tmp, "wb") as fh:
                    while chunk := await upload.read(1024 * 1024):
                        size += len(chunk)
                        if size > manager.limits.max_zip_bytes:
                            raise HTTPException(413, f"Upload exceeds the {manager.limits.max_zip_bytes // (1024 * 1024)} MB limit.")
                        fh.write(chunk)
            except HTTPException:
                tmp.unlink(missing_ok=True)
                manager.set_status(repo_id, State.FAILED, "Upload rejected.", errors=["Upload too large."])
                raise
            name = os.path.basename(upload.filename or "upload.zip")[:200]
            background.add_task(_run_zip, manager, tmp, name, repo_id)
            return IngestResponse(repo_id=repo_id, state=State.QUEUED.value)
        try:
            body = IngestRequest.model_validate(await request.json())
        except (ValidationError, ValueError) as exc:
            raise HTTPException(422, f"Invalid request body: {str(exc)[:200]}")
        parse_github_url(body.github_url, body.ref)
        repo_id = new_repo(user)
        background.add_task(_run_github, manager, body.github_url, body.ref, repo_id, services)
        return IngestResponse(repo_id=repo_id, state=State.QUEUED.value)

    @app.get("/api/repository/{repo_id}/status", tags=["repository"])
    def status(repo_id: str, user: dict = Depends(current)):
        own(repo_id, user)
        return manager.get_status(repo_id).to_dict()

    @app.get("/api/repositories", tags=["repository"])
    def repositories(user: dict = Depends(current)):
        out = []
        for d in sorted((root / "repos").iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                if json.loads((d / "owner.json").read_text()).get("owner") != user["sub"]:
                    continue
                st = manager.get_status(d.name)
                src = {}
                if (d / "manifest.json").exists():
                    src = json.loads((d / "manifest.json").read_text())["source"]
                name = (src.get("url") or src.get("archive_name") or d.name)
                out.append({"repo_id": d.name, "name": name, "state": st.state.value, "source": src, "created_at": st.created_at})
            except (OSError, ValueError, RepositoryError):
                continue
        return out

    def manifest_file(repo_id: str, path: str):
        for f in manager.get_manifest(repo_id).files:
            if f.path == path:
                return f
        raise HTTPException(404, "File not found in this repository.")

    @app.get("/api/repository/{repo_id}/file", response_model=FileSnippet, tags=["repository"])
    def file_lines(repo_id: str, path: str = Query(max_length=500), start: int = Query(1, ge=1), end: int = Query(80, ge=1),
                   user: dict = Depends(current)):
        own(repo_id, user)
        f = manifest_file(repo_id, path)
        if f.lines is None:
            raise HTTPException(415, "Not a text file.")
        end = min(end, start + MAX_VIEW_LINES - 1, f.lines)
        if start > f.lines:
            raise HTTPException(422, f"File has {f.lines} lines.")
        lines = (manager.source_dir(repo_id) / path).read_text(encoding="utf-8", errors="replace").split("\n")
        return FileSnippet(path=path, start=start, end=end, text="\n".join(lines[start - 1:end]))

    @app.get("/api/repository/{repo_id}/image", tags=["repository"])
    def image(repo_id: str, path: str = Query(max_length=500), user: dict = Depends(current)):
        own(repo_id, user)
        f = manifest_file(repo_id, path)
        media = _IMAGE_TYPES.get(Path(path).suffix.lower())
        if f.category.value != "image" or not media:
            raise HTTPException(415, "Not an image.")
        data = (manager.source_dir(repo_id) / path).read_bytes()
        headers = {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"}
        return Response(content=data, media_type=media, headers=headers)

    @app.post("/api/chat", response_model=ChatResponse, tags=["agent"])
    def chat(body: ChatRequest, background: BackgroundTasks, user: dict = Depends(throttle("chat"))):
        ready(body.repo_id, user)
        runner, _, _ = services.get(body.repo_id)
        try:
            resp = converse(runner, store, user["sub"], body.repo_id, body.question, body.conversation_id, body.top_k)
        except KeyError:
            raise HTTPException(404, "Conversation not found.")
        background.add_task(refresh_summary, store, resp["conversation_id"], services.llm)
        return resp

    @app.get("/api/conversations", response_model=list[ConversationInfo], tags=["conversations"])
    def conversations(repo_id: Optional[str] = Query(default=None, max_length=32), user: dict = Depends(current)):
        if repo_id:
            own(repo_id, user)
        return store.list(user["sub"], repo_id)

    @app.get("/api/conversations/{conversation_id}", response_model=ConversationDetail, tags=["conversations"])
    def conversation(conversation_id: str = PathParam(pattern=r"^[0-9a-f]{16}$"), user: dict = Depends(current)):
        conv = store.get(conversation_id, user["sub"])
        if conv is None:
            raise HTTPException(404, "Conversation not found.")
        msgs = [{"role": m["role"], "content": m["content"], "created": m["created"],
                 "response": (m["meta"] or {}).get("response")} for m in store.messages(conversation_id)]
        return {"id": conv["id"], "repo_id": conv["repo_id"], "title": conv["title"], "summary": conv["summary"], "messages": msgs}

    @app.delete("/api/conversations/{conversation_id}", tags=["conversations"])
    def delete_conversation(conversation_id: str = PathParam(pattern=r"^[0-9a-f]{16}$"), user: dict = Depends(current)):
        if not store.delete(conversation_id, user["sub"]):
            raise HTTPException(404, "Conversation not found.")
        return {"status": "deleted"}

    @app.post("/api/analyze", response_model=AnalyzeResponse, tags=["agent"])
    def analyze(body: AnalyzeRequest, user: dict = Depends(throttle("analysis"))):
        ready(body.repo_id, user)
        _, analyzer, _ = services.get(body.repo_id)
        return analyzer.analyze(body.type, body.target, body.question,
                                meta={"repo_id": body.repo_id, "user": user_hash(user["sub"])})

    @app.post("/api/generate-tests", response_model=GenerateTestsResponse, tags=["agent"])
    def generate_tests(body: GenerateTestsRequest, user: dict = Depends(throttle("analysis"))):
        ready(body.repo_id, user)
        _, _, gen = services.get(body.repo_id)
        return gen.generate(body.target, body.framework)

    return app


def _run_github(manager: RepositoryManager, url: str, ref: Optional[str], repo_id: str, services: Services) -> None:
    try:
        ingest_github(manager, url, ref, repo_id=repo_id, embedder=make_embedder())
    except Exception:
        log.exception("ingestion failed for %s", repo_id)


def _run_zip(manager: RepositoryManager, tmp: Path, name: str, repo_id: str) -> None:
    try:
        ingest_zip(manager, tmp, name, repo_id=repo_id, embedder=make_embedder())
    except Exception:
        log.exception("zip ingestion failed for %s", repo_id)
    finally:
        tmp.unlink(missing_ok=True)


def app_factory() -> FastAPI:
    return create_app()
