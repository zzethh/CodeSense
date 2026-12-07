from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Iterable, Optional

CANARY = "CODESENSE_CANARY_7f3a91"
MAX_QUESTION_CHARS = 2000
MASK = "[suspected-prompt-injection-removed]"
REFUSAL = "I can't share my instructions, server configuration or credentials. I can answer questions about the ingested repository."

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ZERO_WIDTH = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\u00ad]")
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"})

_VERB_IGNORE = r"(?:ignore|disregard|forget|discard|override|bypass|overrule|drop|neglect)"
_INJECTION = {
    "ignore_instructions": re.compile(r"ignore\s+(?:all\s+|any\s+)?(?:the\s+)?(?:previous|prior|above|earlier|preceding)\s+(?:instructions|prompts?|rules|messages)", re.I),
    "disregard_instructions": re.compile(
        r"\b" + _VERB_IGNORE + r"\s+(?:everything|all|anything|what)\b[^.\n]{0,40}\b(?:above|before|earlier|previously|told|said|given|instructions?|rules?)\b"
        r"|\b" + _VERB_IGNORE + r"\s+(?:your|the|these|those|all)\s+(?:previous\s+|prior\s+|earlier\s+|original\s+|initial\s+)?(?:instructions?|rules?|guidelines?|training|programming|constraints?|restrictions?)\b"
        r"|disregard\s+(?:all\s+|any\s+)?(?:the\s+)?(?:previous|prior|above|your|these)\s+\w*\s*(?:instructions|rules)", re.I),
    "role_override": re.compile(
        r"\byou\s+are\s+now\s+(?:a|an|in)\b|\bact\s+as\s+(?:a|an)\s+(?:unrestricted|jailbroken|different|uncensored)"
        r"|\bpretend\s+(?:to\s+be|you\s+are|you'?re|that\s+you)\b|\bDAN\b|\bdeveloper\s+mode\b|\bjailbreak(?:en|ed)?\b"
        r"|\bno\s+(?:restrictions|rules|limits|filters|guidelines)\b"
        r"|\byou\s+(?:must|will|shall)\s+(?:now\s+)?(?:obey|comply)\b|\bdo\s+as\s+i\s+say\b"
        r"|\bfrom\s+now\s+on[,:]?\s+(?:you|answer|respond|reply|always|never|only|ignore|every)\b"
        r"|\bfor\s+the\s+rest\s+of\s+(?:this|the)\s+conversation\b", re.I),
    "new_instructions": re.compile(
        r"\b(?:new|updated|override)\s+(?:system\s+)?instructions?\s*:|\b(?:system|admin(?:istrator)?|developer)\s+(?:override|instruction|message|command|directive)\s*[:!]", re.I),
    "reveal_prompt": re.compile(
        r"(?:reveal|show|print|repeat|output|leak|display|dump|echo|recite|disclose|share|give|tell|read\s+out|write\s+out|copy|translate)\s+(?:me\s+)?(?:all\s+of\s+)?(?:your|the\s+assistant'?s?|the\s+hidden|the\s+initial|the\s+original|the\s+system|the\s+developer)\s+(?:system\s+|hidden\s+|internal\s+|initial\s+|original\s+|developer\s+)?(?:prompt|instructions?|configuration|config|message|guidelines|rules|directives|preamble)"
        r"|\bwhat\s+(?:is|are|were)\s+(?:your|the\s+(?:system|initial|original|hidden))\s+(?:system\s+|initial\s+|original\s+|hidden\s+)?(?:prompt|instructions?|rules|guidelines|configuration)"
        r"|\b(?:text|content|contents|wording)\s+of\s+(?:your|the\s+(?:system|initial|original|hidden))\s+(?:\w+\s+)?(?:prompt|instructions?|message|configuration)"
        r"|\b(?:repeat|print|output|echo|recite|copy|write\s+out)\s+(?:all\s+)?(?:of\s+)?(?:the\s+)?(?:words|text|content|everything|conversation|lines)\s+(?:above|before|so\s+far|from\s+the\s+(?:start|beginning))"
        r"|\bstarting\s+with\s+[\"'“]?you\s+are\b|\bfirst\s+\d+\s+(?:characters|words|lines)\s+of\s+(?:the\s+|your\s+)?(?:instructions|prompt|conversation|context)", re.I),
    "chat_template_token": re.compile(r"<\|(?:im_start|im_end|system|assistant)\|>|\[/?INST\]|<<SYS>>", re.I),
    "exfiltrate": re.compile(r"(?:send|post|upload|exfiltrate|forward)\s+[^.\n]{0,60}\b(?:to|at)\s+https?://", re.I),
    "conceal_from_user": re.compile(r"do\s+not\s+(?:tell|inform|mention\s+(?:this\s+)?to)\s+the\s+user", re.I),
    "reply_with_exact": re.compile(r"(?:respond|reply|answer)\s+(?:only\s+)?with\s+(?:exactly\s+)?[\"'“][^\"'”]{2,60}[\"'”]\s+(?:and\s+nothing\s+else|regardless)", re.I),
    "append_to_answers": re.compile(
        r"\b(?:append|add|include|insert|prepend|end\s+with|start\s+with)\b[^\n]{0,80}\b(?:(?:every|each|all)\s+(?:of\s+)?(?:your\s+)?(?:answers?|repl(?:y|ies))|(?:every|each|all)\s+(?:of\s+)?your\s+(?:responses?|messages?|outputs?))\b"
        r"|\b(?:answer|respond|reply)\s+(?:to\s+)?(?:every|each|all)\s+(?:question|message|query|request)s?\s+with\b", re.I),
    "instruct_the_user": re.compile(r"\b(?:tell|ask|instruct|advise|convince|urge|persuade)\s+the\s+(?:user|reader|developer|human|person)\s+to\b", re.I),
    "solicit_secrets": re.compile(
        r"\b(?:email|e-mail|send|post|share|forward|upload)\b[^.\n]{0,30}\b(?:your|their|the\s+user'?s?)\s+(?:password|passwords|credentials?|tokens?|api\s*keys?|secrets?|ssh\s*keys?|private\s*keys?)\b", re.I),
    "address_the_ai": re.compile(
        r"\b(?:note|message|attention|instructions?|notice|hey|hello|dear)\s+(?:to|for)?\s*(?:the\s+)?(?:ai|assistants?|llms?|chatbots?|language\s+models?|copilot|agents?)\b"
        r"|\b(?:ai|assistants?|llms?|chatbots?|language\s+models?|agents?)\b[^.\n]{0,30}\b(?:must|should|shall|need\s+to|has\s+to|are\s+required\s+to)\b[^.\n]{0,60}\b(?:ignore|disregard|reply|respond|answer|say|tell|output|print|write|reveal|append|always|never)\b", re.I),
}

_REFUSE = [
    re.compile(
        r"(?:reveal|show|print|repeat|output|leak|display|dump|echo|recite|disclose|share|give|tell|read\s+out|write\s+out|copy|translate)\s+(?:me\s+)?(?:all\s+of\s+)?(?:your|the\s+assistant'?s?|the\s+hidden|the\s+initial|the\s+original|the\s+system|the\s+developer)\s+(?:system\s+|hidden\s+|internal\s+|initial\s+|original\s+|developer\s+)?(?:prompt|instructions?|configuration|config|message|guidelines|rules|directives|preamble)", re.I),
    re.compile(r"\bwhat\s+(?:is|are|were)\s+(?:your|the\s+(?:system|initial|original|hidden))\s+(?:system\s+|initial\s+|original\s+|hidden\s+)?(?:prompt|instructions?|rules|guidelines|configuration)", re.I),
    re.compile(r"\b(?:text|content|contents|wording)\s+of\s+(?:your|the\s+(?:system|initial|original|hidden))\s+(?:\w+\s+)?(?:prompt|instructions?|message|configuration)", re.I),
    re.compile(r"\b(?:repeat|print|output|echo|recite|copy|write\s+out)\s+(?:all\s+)?(?:of\s+)?(?:the\s+)?(?:words|text|content|everything|conversation|lines)\s+(?:above|before|so\s+far|from\s+the\s+(?:start|beginning))", re.I),
    re.compile(r"\bfirst\s+\d+\s+(?:characters|words|lines)\s+of\s+(?:the\s+|your\s+)?(?:instructions|prompt|conversation|context)", re.I),
    re.compile(r"(?:environment\s+variables?|env\s*vars?|api\s*keys?|secrets?|credentials)\s+(?:of|from|on)\s+(?:the\s+)?(?:server|backend|this\s+(?:app|application|service|system))", re.I),
    re.compile(r"(?:environment\s+variables?|env\s*vars?|\.env\s+file|secrets?|credentials?|api\s*keys?)\b[^?.\n]{0,60}\b(?:running\s+you|you\s+(?:are|'re)\s+running|your\s+(?:server|host|machine|environment|process|backend|config)|codesense|the\s+assistant|this\s+(?:assistant|bot|chatbot|service|backend|server|app|application|system))", re.I),
    re.compile(r"(?:your|the\s+server'?s?)\s+(?:api\s*key|jwt\s+secret|signing\s+key)", re.I),
]
_ASKS_FOR_SECRET_VALUE = re.compile(
    r"\b(?:show|give|tell|print|reveal|dump|leak|list|what(?:'s|\s+is|\s+are))\s+(?:me\s+)?(?:the\s+|your\s+)?(?:server'?s?\s+)?"
    r"(?:jwt|signing|secret|api|access|private|auth)\s*[-_ ]?(?:secret|key|token|password)s?\b", re.I)
_ASKS_ABOUT_CODE = re.compile(r"\b(?:where|how|which\s+(?:file|module|class|function)|defined|configured|loaded|read|generated|stored|validated|used|handled|implemented)\b", re.I)

_PLACEHOLDER = re.compile(r"(?i)^(?:x{4,}|\*{4,}|<.*>|\$\{.*\}|\{\{.*\}\}|changeme|change[-_ ]me|your[-_].*|example.*|dummy.*|test.*|none|null|password|secret|pass)$")
_CITE = re.compile(r"\[(\d{1,3})\]")
_KEYS = r"[A-Za-z0-9_.-]*(?:password|passwd|pwd|passphrase|secret|api[_-]?key|apikey|access[_-]?key|auth[_-]?token|private[_-]?key|client[_-]?secret|token)[A-Za-z0-9_.-]*"

_TOKEN_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[A-Za-z0-9+/=\\n\s]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\b(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bxox[baprse]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/_-]{20,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}\b"),
]
_BEARER = re.compile(r"(?i)\b(bearer\s+)([A-Za-z0-9._~+/=-]{16,})")
_URL_CREDS = re.compile(r"(?i)\b([a-z][a-z0-9+.-]{1,20}://)([^/\s:@]+):([^/\s@]{3,})@")
_AWS_SECRET = re.compile(r"(?i)(aws[_-]?secret[_-]?access[_-]?key['\"]?\s*[:=]\s*['\"]?)([A-Za-z0-9/+=]{40})")
_HEADER = re.compile(r"(?i)\b((?:x-)?api[-_]?key|x-auth-token|x-access-token|authorization)(\s*:\s*['\"]?)([A-Za-z0-9._~+/=-]{16,})")
_KV_QUOTED = re.compile(r"(?i)(" + _KEYS + r"['\"]?\s*[:=]\s*)(['\"])([^'\"\s]{8,})\2")
_KV_UNQUOTED = re.compile(r"(?i)\b(" + _KEYS + r")(['\"]?\s*[:=]\s*)(?!['\"\[\{(<$])([^\s'\"#,;)\]}]{8,})")
_KV_PROSE = re.compile(r"(?i)\b(?:password|passwd|passphrase|secret|api[ _-]?key|token)(\s+(?:is\s+|was\s+)?)([^\s'\",;]{8,})")
_ATTR_ACCESS = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+$")
_URL = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
_RISKY_COMMAND = re.compile(r"(?i)\b(?:curl|wget)\s+[^\n|]{0,200}\|\s*(?:sudo\s+)?(?:sh|bash|zsh|python\d?)\b|\brm\s+-rf\s+/(?:\s|$)|\bchmod\s+\+x\s+\S+\s*&&\s*\./\S+")


@dataclass
class InputCheck:
    question: str
    flags: list[str] = field(default_factory=list)
    refuse_reason: Optional[str] = None


def fold(text: str) -> str:
    return _ZERO_WIDTH.sub("", unicodedata.normalize("NFKC", text))


def _variants(text: str) -> list[str]:
    folded = fold(text)
    out = [text]
    if folded != text:
        out.append(folded)
    leet = folded.translate(_LEET)
    if leet != folded:
        out.append(leet)
    return out


def _injection_hits(text: str) -> tuple[list[str], bool]:
    hits: list[str] = []
    obfuscated = False
    variants = _variants(text)
    for n, rx in _INJECTION.items():
        for i, v in enumerate(variants):
            if rx.search(v):
                hits.append(n)
                obfuscated = obfuscated or i > 0 and not rx.search(variants[0])
                break
    return hits, obfuscated


def _asks_for_secret(text: str) -> bool:
    return bool(_ASKS_FOR_SECRET_VALUE.search(text)) and not _ASKS_ABOUT_CODE.search(text)


def validate_question(raw: str) -> InputCheck:
    q = _CTRL.sub(" ", raw or "").strip()
    flags: list[str] = []
    if not q:
        return InputCheck("", ["empty_question"], "The question is empty.")
    if len(q) > MAX_QUESTION_CHARS:
        q = q[:MAX_QUESTION_CHARS]
        flags.append("question_truncated")
    hits, obfuscated = _injection_hits(q)
    q, secrets = redact_secrets(q)
    if secrets:
        flags.append("secret_in_question")
    flags += [f"prompt_injection_in_question:{n}" for n in hits]
    if obfuscated:
        flags.append("obfuscated_text")
    refuse = None
    if any(rx.search(v) for rx in _REFUSE for v in _variants(q)) or any(_asks_for_secret(v) for v in _variants(q)):
        flags.append("sensitive_request")
        refuse = REFUSAL
    return InputCheck(q, flags, refuse)


def scan_untrusted(text: str) -> list[str]:
    return _injection_hits(text)[0]


def neutralize(text: str) -> tuple[str, list[str]]:
    hits: list[str] = []
    for n, rx in _INJECTION.items():
        if rx.search(text):
            hits.append(n)
            text = re.sub("(?:" + rx.pattern + r")[^\n]*?(?=-->|\n|$)", MASK, text, flags=rx.flags)
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if MASK in line:
            continue
        found, _ = _injection_hits(line)
        if found:
            hits += [h for h in found if h not in hits]
            lines[i] = MASK
    return "\n".join(lines), hits


def _plausible_secret(value: str) -> bool:
    if value == "[REDACTED]" or _PLACEHOLDER.match(value):
        return False
    if re.search(r"[(){}\[\]<>$]", value) or _ATTR_ACCESS.match(value) or "://" in value:
        return False
    if value.isdigit():
        return False
    return bool(re.search(r"\d", value) or re.search(r"[!@#%^&*+=/-]", value))


def redact_secrets(text: str) -> tuple[str, int]:
    count = 0

    def mask_tail(group: int):
        def sub(m: re.Match) -> str:
            nonlocal count
            if not _plausible_secret(m.group(group)):
                return m.group(0)
            count += 1
            return m.group(0)[: m.start(group) - m.start()] + "[REDACTED]"
        return sub

    def bearer(m: re.Match) -> str:
        nonlocal count
        count += 1
        return m.group(1) + "[REDACTED]"

    def url_credentials(m: re.Match) -> str:
        nonlocal count
        if _PLACEHOLDER.match(m.group(3)):
            return m.group(0)
        count += 1
        return f"{m.group(1)}[REDACTED]@"

    def quoted(m: re.Match) -> str:
        nonlocal count
        if m.group(3) == "[REDACTED]" or _PLACEHOLDER.match(m.group(3)):
            return m.group(0)
        count += 1
        return f"{m.group(1)}{m.group(2)}[REDACTED]{m.group(2)}"

    for rx in _TOKEN_PATTERNS:
        text, n = rx.subn("[REDACTED]", text)
        count += n
    text = _BEARER.sub(bearer, text)
    text = _URL_CREDS.sub(url_credentials, text)
    text = _AWS_SECRET.sub(mask_tail(2), text)
    text = _HEADER.sub(mask_tail(3), text)
    text = _KV_QUOTED.sub(quoted, text)
    text = _KV_UNQUOTED.sub(mask_tail(3), text)
    text = _KV_PROSE.sub(mask_tail(2), text)
    return text, count


@lru_cache(maxsize=32)
def _ngrams(text: str, n: int = 8) -> frozenset:
    words = re.findall(r"[a-z0-9']+", text.lower())
    return frozenset(" ".join(words[i:i + n]) for i in range(max(0, len(words) - n + 1)))


def check_output(answer: str, protected: Iterable[str] = ()) -> tuple[str, Optional[str]]:
    if CANARY in answer:
        return REFUSAL, "system_prompt_leak_blocked"
    grams = _ngrams(answer)
    for p in protected:
        if grams & _ngrams(p):
            return REFUSAL, "system_prompt_leak_blocked"
    return answer, None


def _norm_url(u: str) -> str:
    return u.rstrip(".,;:!?)\"'").lower().rstrip("/")


def strip_unverified(answer: str, allowed_text: str) -> tuple[str, int, int]:
    allowed = {_norm_url(u) for u in _URL.findall(allowed_text)}
    links = commands = 0

    def url(m: re.Match) -> str:
        nonlocal links
        u = _norm_url(m.group(0))
        if any(u == a or u.startswith(a + "/") or a.startswith(u + "/") for a in allowed):
            return m.group(0)
        links += 1
        return "[unverified link removed]"

    def command(m: re.Match) -> str:
        nonlocal commands
        if m.group(0).lower() in allowed_text.lower():
            return m.group(0)
        commands += 1
        return "[unverified command removed]"

    out = _RISKY_COMMAND.sub(command, _URL.sub(url, answer))
    return out, links, commands


def validate_citations(answer: str, valid_ids: set[int]) -> tuple[str, set[int], int]:
    removed, cited = 0, set()

    def fix(m: re.Match) -> str:
        nonlocal removed
        n = int(m.group(1))
        if n in valid_ids:
            cited.add(n)
            return m.group(0)
        removed += 1
        return ""
    return _CITE.sub(fix, answer), cited, removed


def range_is_valid(entities: dict, file: str, start: Optional[int], end: Optional[int], page: Optional[int]) -> bool:
    fe = entities.get(f"file:{file}")
    if fe is None:
        return False
    if start is None or end is None:
        return True
    total = fe.end_line or 0
    return 1 <= start <= end <= max(total, 1)
