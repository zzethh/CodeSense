from __future__ import annotations

import os
import time
from typing import Any, Optional

import pandas as pd
import requests
import streamlit as st

API_URL = os.environ.get("CODESENSE_API_URL", "http://localhost:8000").rstrip("/")
SHORT_TIMEOUT = 30
MID_TIMEOUT = 60
LONG_TIMEOUT = 300
TERMINAL_STATES = {"ready", "failed"}
MAX_POLLS = 120
POLL_SECONDS = 3
ANALYSIS_TYPES = ["architecture_consistency", "log_rca", "security", "impact"]
FRAMEWORKS = ["pytest", "unittest", "django"]
LANG_BY_EXT = {
    ".py": "python", ".js": "javascript", ".jsx": "jsx", ".ts": "typescript", ".tsx": "tsx",
    ".java": "java", ".go": "go", ".rs": "rust", ".c": "c", ".h": "c", ".cpp": "cpp",
    ".cc": "cpp", ".hpp": "cpp", ".cs": "csharp", ".rb": "ruby", ".php": "php",
    ".sh": "bash", ".yml": "yaml", ".yaml": "yaml", ".json": "json", ".toml": "toml",
    ".md": "markdown", ".html": "html", ".css": "css", ".sql": "sql", ".xml": "xml",
    ".kt": "kotlin", ".swift": "swift", ".log": "text", ".txt": "text",
}
SEVERITY_ICON = {"high": "🔴", "medium": "🟠", "low": "🟡", "info": "🔵"}
CONF_ICON = {"high": "🟢", "medium": "🟡", "low": "🟠", "none": "⚪"}


class ApiError(Exception):
    pass


def _headers(token: Optional[str]) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"} if token else {}


def _request(method: str, path: str, token: Optional[str], timeout: int, **kw: Any) -> requests.Response:
    try:
        resp = requests.request(method, f"{API_URL}{path}", headers=_headers(token), timeout=timeout, **kw)
    except requests.exceptions.ConnectionError as exc:
        raise ApiError(f"API not reachable at {API_URL}") from exc
    except requests.exceptions.Timeout as exc:
        raise ApiError(f"Request to {path} timed out after {timeout}s") from exc
    except requests.exceptions.RequestException as exc:
        raise ApiError(f"Request failed: {exc}") from exc
    if resp.status_code >= 400:
        detail: Any
        try:
            detail = resp.json().get("detail", resp.text)
        except Exception:
            detail = resp.text or resp.reason
        if isinstance(detail, list):
            detail = "; ".join(str(d.get("msg", d)) if isinstance(d, dict) else str(d) for d in detail)
        raise ApiError(f"{resp.status_code}: {detail}")
    return resp


def api_get(path: str, token: Optional[str], params: Optional[dict] = None, timeout: int = SHORT_TIMEOUT) -> Any:
    return _request("GET", path, token, timeout, params=params).json()


def api_post(path: str, token: Optional[str], payload: Optional[dict] = None, timeout: int = MID_TIMEOUT) -> Any:
    resp = _request("POST", path, token, timeout, json=payload)
    return resp.json() if resp.content else None


def api_upload(path: str, token: Optional[str], filename: str, data: bytes, timeout: int = LONG_TIMEOUT) -> Any:
    files = {"file": (filename, data, "application/zip")}
    return _request("POST", path, token, timeout, files=files).json()


@st.cache_data(show_spinner=False, max_entries=64, ttl=600)
def fetch_image(token: str, repo_id: str, path: str) -> tuple[Optional[bytes], str]:
    try:
        resp = _request("GET", f"/api/repository/{repo_id}/image", token, MID_TIMEOUT, params={"path": path})
        return resp.content, ""
    except ApiError as exc:
        return None, str(exc)


def tok() -> Optional[str]:
    return st.session_state.get("token")


def guess_lang(path: str) -> str:
    return LANG_BY_EXT.get(os.path.splitext(path or "")[1].lower(), "text")


def show_error(exc: Exception) -> None:
    st.error(str(exc))


def init_state() -> None:
    ss = st.session_state
    ss.setdefault("token", None)
    ss.setdefault("username", None)
    ss.setdefault("chats", {})
    ss.setdefault("poll_repo", None)
    ss.setdefault("poll_count", 0)
    ss.setdefault("analysis", None)
    ss.setdefault("tests", None)


def handle_auth_loss(exc: ApiError) -> None:
    if str(exc).startswith("401"):
        st.session_state["token"] = None
        st.session_state["username"] = None


def sidebar_auth() -> None:
    ss = st.session_state
    if ss["token"]:
        st.success(f"Logged in as {ss['username'] or '?'}")
        if st.button("Logout", width="stretch"):
            try:
                api_post("/api/auth/logout", ss["token"])
            except ApiError:
                pass
            ss["token"] = None
            ss["username"] = None
            ss["poll_repo"] = None
            st.rerun()
        return
    login_tab, reg_tab = st.tabs(["Login", "Register"])
    with login_tab:
        with st.form("login_form"):
            user = st.text_input("Username", key="login_user")
            pwd = st.text_input("Password", type="password", key="login_pwd")
            if st.form_submit_button("Login"):
                try:
                    data = api_post("/api/auth/login", None, {"username": user, "password": pwd})
                    ss["token"] = data["access_token"]
                    ss["username"] = user
                    st.rerun()
                except ApiError as exc:
                    show_error(exc)
    with reg_tab:
        with st.form("register_form"):
            user = st.text_input("Username (3-40: letters, digits, _ . -)", key="reg_user")
            pwd = st.text_input("Password (min 8 chars)", type="password", key="reg_pwd")
            if st.form_submit_button("Register"):
                try:
                    data = api_post("/api/auth/register", None, {"username": user, "password": pwd})
                    st.success(f"Registered {data.get('username', user)}. You can log in now.")
                except ApiError as exc:
                    show_error(exc)


def render_status(status: dict) -> None:
    state = status.get("state", "?")
    st.markdown(f"**State:** `{state}`")
    if status.get("message"):
        st.caption(status["message"])
    for err in status.get("errors") or []:
        st.error(str(err))
    for warn in status.get("warnings") or []:
        st.warning(str(warn))
    summary = status.get("summary") or {}
    if summary:
        scalars = {k: v for k, v in summary.items() if isinstance(v, (int, float, str))}
        if scalars:
            st.table(pd.DataFrame({"value": {k: str(v) for k, v in scalars.items()}}))


def poll_section() -> None:
    ss = st.session_state
    repo_id = ss.get("poll_repo")
    if not repo_id:
        return
    st.markdown(f"**Ingesting** `{repo_id}`")
    try:
        status = api_get(f"/api/repository/{repo_id}/status", ss["token"])
    except ApiError as exc:
        handle_auth_loss(exc)
        show_error(exc)
        ss["poll_repo"] = None
        return
    render_status(status)
    done = status.get("state") in TERMINAL_STATES
    if done:
        ss["poll_repo"] = None
        ss["selected_repo"] = repo_id if status.get("state") == "ready" else ss.get("selected_repo")
        return
    c1, c2 = st.columns(2)
    if c1.button("Refresh status"):
        st.rerun()
    if c2.button("Stop polling"):
        ss["poll_repo"] = None
        st.rerun()
    if ss["poll_count"] < MAX_POLLS:
        ss["poll_count"] += 1
        time.sleep(POLL_SECONDS)
        st.rerun()
    else:
        st.info("Auto-polling stopped; press Refresh status to continue.")


def sidebar_ingest() -> None:
    ss = st.session_state
    with st.expander("Ingest a repository"):
        url = st.text_input("GitHub URL", placeholder="https://github.com/owner/repo", key="ingest_url")
        ref = st.text_input("Ref (branch / tag / SHA, optional)", key="ingest_ref")
        if st.button("Ingest from GitHub", disabled=not url.strip()):
            body: dict[str, Any] = {"github_url": url.strip()}
            if ref.strip():
                body["ref"] = ref.strip()
            try:
                data = api_post("/api/repository/ingest", ss["token"], body)
                ss["poll_repo"], ss["poll_count"] = data["repo_id"], 0
                st.rerun()
            except ApiError as exc:
                handle_auth_loss(exc)
                show_error(exc)
        up = st.file_uploader("...or upload a .zip", type=["zip"], key="ingest_zip")
        if st.button("Ingest ZIP", disabled=up is None):
            try:
                data = api_upload("/api/repository/ingest", ss["token"], up.name, up.getvalue())
                ss["poll_repo"], ss["poll_count"] = data["repo_id"], 0
                st.rerun()
            except ApiError as exc:
                handle_auth_loss(exc)
                show_error(exc)
    poll_section()


def sidebar_repo_picker() -> Optional[dict]:
    ss = st.session_state
    try:
        repos = api_get("/api/repositories", ss["token"])
    except ApiError as exc:
        handle_auth_loss(exc)
        show_error(exc)
        return None
    if st.button("Reload repositories"):
        st.rerun()
    if not repos:
        st.info("No repositories yet. Ingest one below.")
        return None
    by_id = {r["repo_id"]: r for r in repos}
    ids = list(by_id)
    default = ss.get("selected_repo")
    idx = ids.index(default) if default in by_id else 0
    chosen = st.selectbox(
        "Repository", ids, index=idx,
        format_func=lambda i: f"{by_id[i].get('name', i)} [{by_id[i].get('state', '?')}]",
    )
    ss["selected_repo"] = chosen
    repo = by_id[chosen]
    st.caption(f"source: {repo.get('source', '?')} | created: {repo.get('created_at', '?')}")
    if repo.get("state") != "ready":
        st.warning(f"State is '{repo.get('state')}'. Only 'ready' repositories can be queried.")
    return repo


def render_confidence(conf: dict) -> None:
    label = conf.get("label", "none")
    st.markdown(f"{CONF_ICON.get(label, '⚪')} **Confidence: {label}** ({conf.get('score', 0):.2f})")
    for reason in conf.get("reasons") or []:
        st.caption(f"- {reason}")


def render_citation(c: dict, repo_id: str, key: str) -> None:
    if c.get("start_line") is not None:
        loc = f"{c['file']}:{c['start_line']}-{c.get('end_line') or c['start_line']}"
    elif c.get("page") is not None:
        loc = f"{c['file']} (page {c['page']})"
    else:
        loc = c["file"]
    title = f" - {c['title']}" if c.get("title") else ""
    st.markdown(f"**[{c['id']}]** `{loc}`{title}")
    st.caption(
        f"kind: {c.get('kind', '?')} | sources: {', '.join(c.get('sources') or []) or '-'} "
        f"| score: {c.get('score', 0):.3f}" + (f" | entity: {c['entity_id']}" if c.get("entity_id") else "")
    )
    if c.get("is_image"):
        data, err = fetch_image(tok() or "", repo_id, c["file"])
        if data:
            try:
                st.image(data, caption=c["file"])
            except Exception:
                st.caption(f"Image could not be rendered inline (e.g. SVG): {c['file']}")
        else:
            st.caption(f"Image not available ({err}): {c['file']}")
    if c.get("snippet"):
        st.code(c["snippet"], language=guess_lang(c["file"]))


def render_citations(cites: list[dict], repo_id: str, key: str) -> None:
    if not cites:
        st.caption("No citations.")
    for i, c in enumerate(cites):
        render_citation(c, repo_id, f"{key}_{i}")
        st.divider()


def render_trace(trace: dict) -> None:
    st.caption(f"total_ms: {trace.get('total_ms', 0):.0f} | llm_calls: {trace.get('llm_calls', 0)}")
    spans = trace.get("spans") or []
    if spans:
        st.markdown("**Spans**")
        st.dataframe(pd.DataFrame([{"name": s["name"], "ms": s["ms"], "info": str(s.get("info", {}))} for s in spans]),
                     width="stretch", hide_index=True)
    calls = trace.get("tool_calls") or []
    if calls:
        st.markdown("**Tool calls**")
        st.dataframe(pd.DataFrame([{"tool": t["tool"], "args": str(t.get("args", {})),
                                    "results": t.get("results", 0), "ms": t.get("ms", 0)} for t in calls]),
                     width="stretch", hide_index=True)


def render_guardrails(g: dict) -> None:
    st.write({"input_flags": g.get("input_flags", []), "redactions": g.get("redactions", 0),
              "invalid_citations_removed": g.get("invalid_citations_removed", 0),
              "abstained_reason": g.get("abstained_reason")})
    if g.get("injection_flags"):
        st.markdown("**Injection flags (suspicious retrieved content)**")
        st.dataframe(pd.DataFrame([{k: str(v) for k, v in f.items()} for f in g["injection_flags"]]),
                     width="stretch", hide_index=True)


def render_limitations(items: list[str]) -> None:
    if items:
        st.markdown("**Limitations**")
        for lim in items:
            st.markdown(f"- {lim}")


def render_chat_payload(msg: dict, repo_id: str, key: str) -> None:
    resp = msg.get("response")
    if not resp:
        return
    if resp.get("abstained"):
        st.warning("The assistant abstained: evidence was insufficient to answer reliably.")
    render_confidence(resp["confidence"])
    render_limitations(resp.get("limitations") or [])
    cites = resp.get("citations") or []
    with st.expander(f"Evidence ({len(cites)})"):
        render_citations(cites, repo_id, key)
    plan = resp.get("plan") or {}
    with st.expander("Plan"):
        st.write({"route": plan.get("route"), "route_reasons": plan.get("route_reasons", []),
                  "resolved_question": plan.get("resolved_question"), "rewritten_query": plan.get("rewritten_query"),
                  "sub_questions": plan.get("sub_questions", []), "intent": plan.get("intent"),
                  "entities": plan.get("entities", []), "steps": plan.get("steps", []),
                  "filters": plan.get("filters", {}), "iterations": plan.get("iterations", 1)})
    with st.expander("Trace"):
        render_trace(resp.get("trace") or {})
    with st.expander("Guardrails"):
        render_guardrails(resp.get("guardrails") or {})
    st.caption(f"mode: {resp.get('mode', {})}")
    if resp.get("memory"):
        st.caption(f"memory: {resp['memory']}")


def load_conversation(conv_id: str) -> list[dict]:
    data = api_get(f"/api/conversations/{conv_id}", tok())
    return [{"role": m["role"], "content": m["content"], "response": m.get("response")} for m in data.get("messages", [])]


def tab_chat(repo: dict) -> None:
    repo_id = repo["repo_id"]
    ss = st.session_state
    conv_ids: dict = ss.setdefault("conv_id", {})
    try:
        convs = api_get("/api/conversations", tok(), params={"repo_id": repo_id})
    except ApiError as exc:
        handle_auth_loss(exc)
        show_error(exc)
        convs = []
    by_id = {c["id"]: c for c in convs}
    NEW = "New conversation"
    options = [NEW] + [c["id"] for c in convs]
    pick_key = f"conv_pick_{repo_id}"

    def on_pick() -> None:
        choice = ss[pick_key]
        conv_ids[repo_id] = None if choice == NEW else choice
        ss.setdefault("chats", {}).pop(repo_id, None)

    current = conv_ids.get(repo_id)
    want = current if current in by_id else NEW
    if ss.get(pick_key) != want:
        ss[pick_key] = want
    left, right = st.columns([4, 1])
    left.selectbox("Conversation", options, key=pick_key, on_change=on_pick,
                   format_func=lambda i: NEW if i == NEW else f"{by_id[i]['title'] or i}  ({by_id[i]['messages']} messages)")
    conv_id = conv_ids.get(repo_id)
    if right.button("Delete", disabled=conv_id is None, key=f"conv_del_{repo_id}"):
        try:
            _request("DELETE", f"/api/conversations/{conv_id}", tok(), SHORT_TIMEOUT)
        except ApiError as exc:
            show_error(exc)
        conv_ids[repo_id] = None
        ss.setdefault("chats", {}).pop(repo_id, None)
        st.rerun()
    if repo_id not in ss["chats"]:
        try:
            ss["chats"][repo_id] = load_conversation(conv_id) if conv_id else []
        except ApiError as exc:
            show_error(exc)
            ss["chats"][repo_id] = []
    msgs: list[dict] = ss["chats"][repo_id]
    st.caption("The conversation is saved on the server. The assistant sees the last 5 exchanges plus a running summary of older ones.")
    for i, m in enumerate(msgs):
        with st.chat_message(m["role"]):
            st.markdown(m["content"])
            if m["role"] == "assistant":
                render_chat_payload(m, repo_id, f"chat{i}")
    ready = repo.get("state") == "ready"
    q = st.chat_input("Ask about this repository" if ready else "Repository is not ready", disabled=not ready)
    if not q:
        return
    msgs.append({"role": "user", "content": q})
    with st.chat_message("user"):
        st.markdown(q)
    with st.chat_message("assistant"):
        try:
            with st.spinner("Thinking..."):
                resp = api_post("/api/chat", tok(), {"repo_id": repo_id, "question": q, "conversation_id": conv_id},
                                timeout=LONG_TIMEOUT)
            conv_ids[repo_id] = resp.get("conversation_id") or conv_id
            m = {"role": "assistant", "content": resp.get("answer", ""), "response": resp}
            msgs.append(m)
            st.markdown(m["content"])
            render_chat_payload(m, repo_id, f"chat{len(msgs) - 1}")
        except ApiError as exc:
            handle_auth_loss(exc)
            show_error(exc)
            msgs.pop()


def render_analysis(res: dict, repo_id: str) -> None:
    st.markdown(f"### Summary ({res.get('type')})")
    st.markdown(res.get("summary", ""))
    render_confidence(res.get("confidence") or {})
    render_limitations(res.get("limitations") or [])
    findings = res.get("findings") or []
    st.markdown(f"### Findings ({len(findings)})")
    for i, f in enumerate(findings):
        icon = SEVERITY_ICON.get(f.get("severity") or "info", "🔵")
        with st.container(border=True):
            st.markdown(f"{icon} **{f.get('title', '')}**  `{f.get('severity') or 'info'}`")
            st.markdown(f.get("description", ""))
            if f.get("evidence"):
                st.caption("Evidence")
                render_citations(f["evidence"], repo_id, f"find{i}")
    with st.expander(f"All cited sources ({len(res.get('citations') or [])})"):
        render_citations(res.get("citations") or [], repo_id, "anc")
    with st.expander("Trace"):
        render_trace(res.get("trace") or {})
    with st.expander("Guardrails"):
        render_guardrails(res.get("guardrails") or {})
    st.caption(f"mode: {res.get('mode', {})}")


def tab_analyze(repo: dict) -> None:
    repo_id = repo["repo_id"]
    st.markdown("Run a targeted investigation. The target is a symbol, file path, image, log or spec depending on the type.")
    atype = st.selectbox("Analysis type", ANALYSIS_TYPES, key="an_type")
    hints = {"architecture_consistency": "image or doc path, openapi.yaml, or a .sql file",
             "log_rca": "log or test-report path (or paste a stack trace in the question box)",
             "security": "file path, glob such as src/*, or a symbol (empty = whole repository)",
             "impact": "symbol such as PurchaseOrder.cancel_order, or a file path"}
    target = st.text_input("Target", key="an_target", help=hints[atype], placeholder=hints[atype])
    question = st.text_area("Optional question or pasted stack trace", key="an_question", height=90)
    if st.button("Run analysis", disabled=repo.get("state") != "ready"):
        body = {"repo_id": repo_id, "type": atype}
        if target.strip():
            body["target"] = target.strip()
        if question.strip():
            body["question"] = question.strip()
        try:
            with st.spinner("Analysing..."):
                st.session_state["analysis"] = (repo_id, api_post("/api/analyze", tok(), body, timeout=LONG_TIMEOUT))
        except ApiError as exc:
            handle_auth_loss(exc)
            show_error(exc)
    cur = st.session_state.get("analysis")
    if cur and cur[0] == repo_id:
        render_analysis(cur[1], repo_id)


def render_tests(res: dict, repo_id: str) -> None:
    st.markdown(f"### Tests for `{res.get('target', '')}`")
    st.warning("These tests are suggestions for review. They were NOT executed.")
    if res.get("behavior"):
        st.markdown("**Target behaviour**")
        st.markdown(res["behavior"])
    st.markdown(f"**Generated tests** ({res.get('framework')}) - syntax valid: {'yes' if res.get('syntax_valid') else 'NO'}")
    st.code(res.get("tests_code") or "(nothing generated)", language="python")
    if res.get("existing_tests"):
        st.markdown("**Existing tests that touch the target**")
        for t in res["existing_tests"]:
            st.markdown(f"- {t}")
    for w in res.get("warnings") or []:
        st.caption(f"warning: {w}")
    with st.expander(f"Cited sources ({len(res.get('citations') or [])})"):
        render_citations(res.get("citations") or [], repo_id, "tests")
    st.caption(f"mode: {res.get('mode', {})}")


def tab_tests(repo: dict) -> None:
    repo_id = repo["repo_id"]
    target = st.text_input("Function, method or class", key="gt_target",
                           placeholder="StockItem.save  or  path/file.py::name")
    framework = st.selectbox("Framework", FRAMEWORKS, key="gt_framework")
    if st.button("Generate tests", disabled=repo.get("state") != "ready" or not target.strip()):
        try:
            with st.spinner("Generating..."):
                st.session_state["tests"] = (repo_id, api_post(
                    "/api/generate-tests", tok(), {"repo_id": repo_id, "target": target.strip(), "framework": framework},
                    timeout=LONG_TIMEOUT))
        except ApiError as exc:
            handle_auth_loss(exc)
            show_error(exc)
    cur = st.session_state.get("tests")
    if cur and cur[0] == repo_id:
        render_tests(cur[1], repo_id)


def tab_repository(repo: dict) -> None:
    repo_id = repo["repo_id"]
    try:
        status = api_get(f"/api/repository/{repo_id}/status", tok())
    except ApiError as exc:
        handle_auth_loss(exc)
        show_error(exc)
        return
    st.markdown(f"### {repo.get('name', repo_id)}")
    st.caption(f"id: {repo_id} | updated: {status.get('updated_at', '?')}")
    render_status(status)
    summary = status.get("summary") or {}
    nested = {k: v for k, v in summary.items() if isinstance(v, (dict, list))}
    for k, v in nested.items():
        st.markdown(f"**{k}**")
        if isinstance(v, dict) and all(isinstance(x, (int, float, str)) for x in v.values()):
            st.table(pd.DataFrame({"value": {a: str(b) for a, b in v.items()}}))
        else:
            st.write(v)
    st.markdown("### View file lines")
    path = st.text_input("File path (repo-relative)", key="vf_path")
    c1, c2 = st.columns(2)
    start = c1.number_input("Start line", min_value=1, value=1, step=1, key="vf_start")
    end = c2.number_input("End line", min_value=1, value=60, step=1, key="vf_end")
    if st.button("View", disabled=not path.strip()):
        try:
            data = api_get(f"/api/repository/{repo_id}/file", tok(),
                           {"path": path.strip(), "start": int(start), "end": int(end)})
            st.caption(f"{data['path']}:{data['start']}-{data['end']}")
            st.code(data["text"], language=guess_lang(data["path"]), line_numbers=True, wrap_lines=True) \
                if _supports_line_numbers() else st.code(data["text"], language=guess_lang(data["path"]))
        except ApiError as exc:
            handle_auth_loss(exc)
            show_error(exc)


def _supports_line_numbers() -> bool:
    import inspect
    params = inspect.signature(st.code).parameters
    return "line_numbers" in params and "wrap_lines" in params


def main() -> None:
    st.set_page_config(page_title="CodeSense", layout="wide")
    init_state()
    st.title("CodeSense")
    st.caption("Multimodal agentic RAG assistant for software repositories")

    repo: Optional[dict] = None
    with st.sidebar:
        st.markdown(f"**API:** `{API_URL}`")
        sidebar_auth()
        if tok():
            st.divider()
            repo = sidebar_repo_picker()
            sidebar_ingest()

    if not tok():
        st.info("Log in or register from the sidebar to begin.")
        return
    if repo is None:
        st.info("Select or ingest a repository from the sidebar.")
        return

    t_chat, t_an, t_gen, t_repo = st.tabs(["Chat", "Analyze", "Generate tests", "Repository"])
    with t_chat:
        tab_chat(repo)
    with t_an:
        tab_analyze(repo)
    with t_gen:
        tab_tests(repo)
    with t_repo:
        tab_repository(repo)


main()
