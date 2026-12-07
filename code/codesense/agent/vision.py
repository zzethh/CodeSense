from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Optional

from .llm import LLMError
from .retrieval import Evidence

_RASTER = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_IMAGES = 2
PROMPT = ("You are looking at an image from a software project's documentation (a UI screenshot or a diagram). "
          "Describe, in at most 120 words, what it shows: screen/page name, visible UI elements, labels and text, "
          "or the components and arrows of the diagram. Be literal; do not guess beyond what is visible.")


def describe_images(llm, source_dir: Path, evidence: list[Evidence], cache_path: Optional[Path]) -> tuple[int, int]:
    if not getattr(llm, "supports_vision", False):
        return 0, 0
    cache: dict = {}
    if cache_path and cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text())
        except (OSError, ValueError):
            cache = {}
    calls = 0
    done = 0
    for ev in evidence:
        if done >= MAX_IMAGES:
            break
        c = ev.chunk
        ext = Path(c.file).suffix.lower()
        if c.category != "image" or ext not in _RASTER:
            continue
        path = (source_dir / c.file)
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if len(data) > MAX_IMAGE_BYTES:
            continue
        key = f"{llm.vision_name}:{hashlib.sha256(data).hexdigest()}"
        desc = cache.get(key)
        if desc is None:
            try:
                desc = llm.chat([{"role": "system", "content": PROMPT},
                                 {"role": "user", "content": [
                                     {"type": "text", "text": f"Context from the docs: {c.text[-300:]}"},
                                     {"type": "image_url", "image_url": {"url": f"data:{_RASTER[ext]};base64,{base64.b64encode(data).decode()}"}}]}],
                                vision=True, max_tokens=220)
            except LLMError:
                continue
            calls += 1
            cache[key] = desc
        ev.text += f"\nVision description: {desc}"
        ev.chunk.meta = {**ev.chunk.meta, "vision": True}
        done += 1
    if calls and cache_path:
        try:
            cache_path.write_text(json.dumps(cache, indent=1))
        except OSError:
            pass
    return done, calls
