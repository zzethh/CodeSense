from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Optional


class LLMError(RuntimeError):
    pass


@dataclass(frozen=True)
class LLMConfig:
    base_url: str = "http://localhost:11434/v1"
    model: str = "qwen3-coder:30b"
    vision_model: str = "gemma3:27b"
    api_key: str = ""
    timeout_s: int = 600
    temperature: float = 0.0
    max_tokens: int = 1400
    mode: str = "auto"

    @classmethod
    def from_env(cls) -> "LLMConfig":
        e = os.environ.get
        return cls(base_url=e("CODESENSE_LLM_BASE_URL", cls.base_url).rstrip("/"),
                   model=e("CODESENSE_LLM_MODEL", cls.model), vision_model=e("CODESENSE_VISION_MODEL", cls.vision_model),
                   api_key=e("CODESENSE_LLM_API_KEY", ""), timeout_s=int(e("CODESENSE_LLM_TIMEOUT_S", cls.timeout_s)),
                   mode=e("CODESENSE_LLM", "auto").lower())


_THINK = re.compile(r"<think>.*?</think>", re.S)


class OpenAICompatClient:

    supports_vision = True

    def __init__(self, config: LLMConfig):
        self.config = config
        self.name = config.model
        self.vision_name = config.vision_model
        self.calls = 0

    def _post(self, path: str, payload: dict, timeout: Optional[int] = None) -> dict:
        req = urllib.request.Request(self.config.base_url + path, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json",
                                              **({"Authorization": f"Bearer {self.config.api_key}"} if self.config.api_key else {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.config.timeout_s) as resp:
                return json.loads(resp.read())
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise LLMError(f"LLM request failed: {type(exc).__name__}: {str(exc)[:200]}") from exc

    def chat(self, messages: list[dict], *, max_tokens: Optional[int] = None, vision: bool = False,
             json_mode: bool = False) -> str:
        payload = {"model": self.config.vision_model if vision else self.config.model, "messages": messages,
                   "temperature": self.config.temperature, "seed": 7,
                   "max_tokens": max_tokens or self.config.max_tokens}
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        self.calls += 1
        data = self._post("/chat/completions", payload)
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError("Unexpected LLM response shape.") from exc
        return _THINK.sub("", text).strip()


class NoLLM:

    name = "extractive"
    vision_name = ""
    supports_vision = False
    calls = 0

    def chat(self, *a, **k) -> str:
        raise LLMError("No LLM configured.")


_avail_cache: dict[str, tuple[float, bool]] = {}


def _reachable(config: LLMConfig) -> bool:
    now = time.time()
    hit = _avail_cache.get(config.base_url)
    if hit and now - hit[0] < 30:
        return hit[1]
    try:
        req = urllib.request.Request(config.base_url + "/models")
        with urllib.request.urlopen(req, timeout=3) as r:
            ok = r.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        ok = False
    _avail_cache[config.base_url] = (now, ok)
    return ok


def get_llm(config: Optional[LLMConfig] = None):
    config = config or LLMConfig.from_env()
    if config.mode == "off" or not _reachable(config):
        return NoLLM()
    return OpenAICompatClient(config)
