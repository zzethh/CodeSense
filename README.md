# CodeSense: Multimodal Agentic RAG AI Software Engineering Assistant

CodeSense ingests a public GitHub repository (or a ZIP) and answers engineering questions about it with cited evidence.
It understands source code, documentation, PDFs, images and diagrams, OpenAPI files, SQL schemas, logs and test reports,
links them together (for example README diagram -> code that implements it), and plans its own retrieval with tools.

Stack: Streamlit (UI) -> FastAPI (backend, JWT auth) -> LangGraph (agent) -> NetworkX graph + BM25 (+ optional ChromaDB)
-> a local open-weight LLM through Ollama (`qwen3-coder:30b`, vision `gemma3:27b`). Nothing is sent to an external service;
without an LLM the system still runs and gives extractive answers.

Target repository: InvenTree (https://github.com/inventree/InvenTree, MIT licence, commit `1cfb5b60e4`).

## Run it (about 5 minutes)

```bash
cd code
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
export CODESENSE_JWT_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
.venv/bin/python -m codesense.api                                                    # terminal 1: API on :8000
CODESENSE_API_URL=http://localhost:8000 .venv/bin/streamlit run codesense/ui/app.py   # terminal 2: UI on :8501
```

Open http://localhost:8501, register, ingest `https://github.com/inventree/InvenTree` (about 2 minutes) and ask questions.
An LLM is optional: install Ollama and `ollama pull qwen3-coder:30b gemma3:27b` for written answers (details in `code/REPRODUCE.txt`).

Tests (no network or LLM needed): `cd code && .venv/bin/pytest -q` (229 tests).
Evaluation: `cd code && .venv/bin/python -m codesense.evaluation.evaluate --judge` (40 questions; recorded runs are in `code/evaluation_results/`).

## What is where

| Requirement of the brief | Where |
|---|---|
| Source code | `code/codesense/` (one package per pipeline stage: `repository`, `parsing`, `normalize`, `index`, `agent`, `api`, `ui`, `evaluation`) |
| Setup and run instructions | `code/REPRODUCE.txt` |
| Full description (pipeline, parsing, normalization format, knowledge base, retrieval, reranking, guardrails, memory, design choices, file structure, limitations) | `code/README.md` |
| Architecture diagram | `code/README.md`, section 4 |
| Target repository, licence, commit, rationale | `context/TARGET_REPO.md` and the top of this file |
| The five required endpoints and their examples | `POST /api/repository/ingest`, `GET /api/repository/{id}/status`, `POST /api/chat`, `POST /api/analyze`, `POST /api/generate-tests`; reference with real responses in `code/API.md`; Swagger UI at `/docs` |
| Authentication | argon2 password hashes, JWT with expiry and logout (`code/codesense/api/auth.py`) |
| Dependencies and environment | `code/requirements.txt`, `code/.env.example` (placeholders only) |
| Evaluation questions, expected evidence, actual outputs, metrics, failure analysis | `code/codesense/evaluation/questions.json`, `code/evaluation_results/<run>/report.md` and `results.jsonl` |
| Tests | `code/tests/` |
| Design decisions and known limitations | `code/README.md` sections 17 and 21, `context/DESIGN.md` |

## Notes for reviewers

- `code/codesense/evaluation/demo_repo/` is a small repository written for this project ("mini-shop"). It contains **planted
  weaknesses, a fake AWS-style key (generated when the demo ZIP is built, not stored in the files) and a prompt-injection payload on purpose**, to test the security
  and guardrail features. It is not real code or real credentials. The guardrail tests in `code/tests/` build their fake secret samples at run time, so no key-shaped string is stored in the repository and GitHub secret scanning has nothing to flag.
- The InvenTree sources are **not** included; the system clones them at run time. Evaluation result files quote short snippets
  of InvenTree (MIT licence) as evidence.
- Latest evaluation (run 7, 40 questions): 39 passed; the one failure and every earlier failure, with its cause and fix, is
  listed in `code/README.md` section 18. Pass rates use lenient, pre-written expectations; the lexical metrics in the same table
  (groundedness 69%, Recall@8 0.89) are the more honest quality signal.
- No secrets are committed: configuration is by environment variables and `.env.example` holds placeholders.
