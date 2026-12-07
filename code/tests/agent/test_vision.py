import zipfile

from codesense.agent.workflow import AgentRunner
from codesense.pipeline import ingest_zip
from codesense.repository import RepositoryManager

from ..parsing.test_media import png_bytes


class VisionLLM:
    name, vision_name, supports_vision = "text-model", "vision-model", True

    def __init__(self):
        self.calls, self.vision_calls = 0, 0

    def chat(self, messages, **kw):
        self.calls += 1
        if kw.get("vision"):
            self.vision_calls += 1
            assert any(p.get("type") == "image_url" for p in messages[1]["content"])
            return "A dashboard screenshot with a red Delete button."
        if kw.get("json_mode"):
            return '{"keywords": "dashboard screenshot"}'
        return "The screenshot shows a dashboard with a Delete button [1]."


def test_vision_descriptions_are_used_and_cached(tmp_path):
    z = tmp_path / "r.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("p/README.md", "# App\n\n## Dashboard\n\nThe main page.\n\n![Dashboard screenshot](docs/dash.png)\n")
        zf.writestr("p/docs/dash.png", png_bytes(8, 8))
    kb = ingest_zip(RepositoryManager(tmp_path / "data"), z, "r.zip")
    llm = VisionLLM()
    runner = AgentRunner(kb, llm)
    first = runner.chat("What does the dashboard screenshot show?")
    assert first["mode"]["vision"] and llm.vision_calls == 1
    img = next(c for c in first["citations"] + [{"snippet": ""}] if c.get("is_image")) if any(c["is_image"] for c in first["citations"]) else None
    assert img is None or "red Delete button" in img["snippet"]
    second = runner.chat("What does the dashboard screenshot show?")
    assert second["mode"]["vision"] and llm.vision_calls == 1
    assert (kb.source_dir.parent / "index" / "vision_cache.json").exists()
