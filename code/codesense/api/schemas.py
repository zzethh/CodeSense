from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserInfo(BaseModel):
    username: str


class IngestRequest(BaseModel):
    github_url: str = Field(max_length=500, description="https://github.com/<owner>/<repo>[/tree/<ref>]")
    ref: Optional[str] = Field(default=None, max_length=200, description="branch, tag or full commit SHA")


class IngestResponse(BaseModel):
    repo_id: str
    state: str


class FileSnippet(BaseModel):
    path: str
    start: int
    end: int
    text: str


class Citation(BaseModel):
    id: int
    file: str
    kind: str
    title: str = ""
    start_line: Optional[int] = None
    end_line: Optional[int] = None
    page: Optional[int] = None
    snippet: str = ""
    score: float = 0.0
    sources: list[str] = []
    entity_id: Optional[str] = None
    is_image: bool = False


class Confidence(BaseModel):
    score: float
    label: Literal["high", "medium", "low", "none"]
    reasons: list[str] = []


class ToolCall(BaseModel):
    tool: str
    args: dict[str, Any] = {}
    results: int = 0
    ms: float = 0.0


class Span(BaseModel):
    name: str
    ms: float
    info: dict[str, Any] = {}


class Trace(BaseModel):
    request_id: Optional[str] = None
    spans: list[Span] = []
    tool_calls: list[ToolCall] = []
    total_ms: float = 0.0
    llm_calls: int = 0


class GuardrailReport(BaseModel):
    input_flags: list[str] = []
    injection_flags: list[dict[str, Any]] = []
    redactions: int = 0
    invalid_citations_removed: int = 0
    unverified_links_removed: int = 0
    unverified_commands_removed: int = 0
    abstained_reason: Optional[str] = None


class Plan(BaseModel):
    intent: str
    entities: list[str] = []
    steps: list[str] = []
    filters: dict[str, Any] = {}
    iterations: int = 1
    route: str = "simple"
    route_reasons: list[str] = []
    resolved_question: Optional[str] = None
    rewritten_query: Optional[str] = None
    sub_questions: list[str] = []


class ChatRequest(BaseModel):
    repo_id: str
    question: str = Field(min_length=2, max_length=2000)
    conversation_id: Optional[str] = Field(default=None, pattern=r"^[0-9a-f]{16}$")
    top_k: int = Field(default=8, ge=1, le=20)


class ChatResponse(BaseModel):
    answer: str
    citations: list[Citation] = []
    confidence: Confidence
    limitations: list[str] = []
    abstained: bool = False
    plan: Plan
    trace: Trace
    guardrails: GuardrailReport
    mode: dict[str, Any] = {}
    conversation_id: Optional[str] = None
    memory: dict[str, Any] = {}


class ConversationInfo(BaseModel):
    id: str
    repo_id: str
    title: str
    created: float
    updated: float
    messages: int


class StoredMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str
    created: float
    response: Optional[dict[str, Any]] = None


class ConversationDetail(BaseModel):
    id: str
    repo_id: str
    title: str
    summary: str = ""
    messages: list[StoredMessage] = []


AnalysisType = Literal["architecture_consistency", "log_rca", "security", "impact"]


class AnalyzeRequest(BaseModel):
    repo_id: str
    type: AnalysisType
    target: Optional[str] = Field(default=None, max_length=300)
    question: Optional[str] = Field(default=None, max_length=2000)


class Finding(BaseModel):
    title: str
    severity: Optional[Literal["info", "low", "medium", "high"]] = None
    description: str
    evidence: list[Citation] = []


class AnalyzeResponse(BaseModel):
    type: AnalysisType
    summary: str
    findings: list[Finding] = []
    citations: list[Citation] = []
    confidence: Confidence
    limitations: list[str] = []
    trace: Trace
    guardrails: GuardrailReport
    mode: dict[str, Any] = {}


class GenerateTestsRequest(BaseModel):
    repo_id: str
    target: str = Field(max_length=300)
    framework: Literal["pytest", "unittest", "django"] = "pytest"


class GenerateTestsResponse(BaseModel):
    target: str
    file: Optional[str] = None
    behavior: str
    tests_code: str
    framework: str
    syntax_valid: bool
    existing_tests: list[str] = []
    warnings: list[str] = []
    citations: list[Citation] = []
    mode: dict[str, Any] = {}
