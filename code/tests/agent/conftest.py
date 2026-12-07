import pytest

from codesense.agent.analysis import Analyzer
from codesense.agent.llm import NoLLM
from codesense.agent.testgen import TestGenerator
from codesense.agent.workflow import AgentRunner
from codesense.evaluation.demo import build_demo_zip
from codesense.pipeline import ingest_zip
from codesense.repository import RepositoryManager


@pytest.fixture(scope="session")
def demo(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("demo")
    mgr = RepositoryManager(tmp / "data")
    kb = ingest_zip(mgr, build_demo_zip(tmp / "mini-shop.zip"), "mini-shop.zip")
    return mgr, kb


@pytest.fixture(scope="session")
def kb(demo):
    return demo[1]


@pytest.fixture
def analyzer(kb):
    return Analyzer(kb, NoLLM())


@pytest.fixture
def runner(kb):
    return AgentRunner(kb, NoLLM())


class ScriptedLLM:
    name = "scripted"
    vision_name = ""
    supports_vision = False

    def __init__(self, reply: str):
        self.reply, self.calls, self.prompts = reply, 0, []

    def chat(self, messages, **kw):
        self.calls += 1
        self.prompts.append(messages)
        if kw.get("json_mode"):
            return '{"keywords": "order service create"}'
        return self.reply
