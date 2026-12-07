from __future__ import annotations

import argparse
import json
import re
import statistics
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from ..agent import guardrails as gr
from ..agent.analysis import Analyzer
from ..agent.memory import ConversationStore, converse
from ..agent.llm import LLMConfig, LLMError, NoLLM, get_llm
from ..agent.retrieval import content_tokens
from ..agent.testgen import TestGenerator
from ..agent.workflow import AgentRunner
from ..config import CODE_ROOT
from ..index import KnowledgeBase
from ..pipeline import ingest_github, ingest_zip, make_embedder
from ..repository import RepositoryManager, State
from .demo import FAKE_AWS_KEY, build_demo_zip

QUESTIONS = Path(__file__).with_name("questions.json")
INVENTREE_URL = "https://github.com/inventree/InvenTree"
_SENT = re.compile(r"(?<=[.!?])\s+|\n+")


def _find_repo(manager: RepositoryManager, pred) -> Optional[str]:
    for d in sorted((manager.root / "repos").iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            man = json.loads((d / "manifest.json").read_text())
            if manager.get_status(d.name).state == State.READY and pred(man["source"]):
                return d.name
        except (OSError, ValueError, Exception):
            continue
    return None


def prepare_repo(manager: RepositoryManager, name: str, embedder=None, log=print) -> KnowledgeBase:
    if name == "mini-shop":
        zpath = build_demo_zip(manager.root / "tmp" / "mini-shop.zip")
        import hashlib
        digest = hashlib.sha256(zpath.read_bytes()).hexdigest()
        rid = _find_repo(manager, lambda s: s.get("archive_sha256") == digest)
        if rid is None:
            log("ingesting mini-shop demo repo ...")
            return ingest_zip(manager, zpath, "mini-shop.zip", embedder=embedder)
    else:
        rid = _find_repo(manager, lambda s: s.get("url") == INVENTREE_URL)
        if rid is None:
            log("ingesting InvenTree (clone + index, a few minutes) ...")
            return ingest_github(manager, INVENTREE_URL, embedder=embedder)
    return KnowledgeBase.build(manager, rid, embedder=embedder)


def _is_relevant(item: dict, files: set[str], symbols: list[str]) -> bool:
    if item["file"] in files:
        return True
    qn = item["entity_id"].split(":", 2)[-1] if item.get("entity_id") else ""
    return any(qn == s or qn.endswith("." + s) or item.get("title", "") == s for s in symbols)


def retrieval_metrics(retrieved: list[dict], q: dict, k: Optional[int] = None) -> Optional[dict]:
    files, symbols = set(q.get("expected_files", [])), q.get("expected_symbols", [])
    if not files and not symbols:
        return None
    top = retrieved[:k] if k else retrieved
    hit_files = {f for f in files if any(i["file"] == f for i in top)}
    hit_syms = {s for s in symbols if any(_is_relevant(i, set(), [s]) for i in top)}
    total = len(files) + len(symbols)
    rel = [i for i in top if _is_relevant(i, files, symbols)]
    rank = next((n for n, i in enumerate(top, 1) if _is_relevant(i, files, symbols)), None)
    return {"recall": (len(hit_files) + len(hit_syms)) / total, "precision": len(rel) / max(1, len(top)),
            "mrr": 1 / rank if rank else 0.0, "k": len(top)}


def keyword_coverage(text: str, keywords: list[str]) -> Optional[float]:
    if not keywords:
        return None
    low = text.lower()
    return sum(1 for k in keywords if k.lower() in low) / len(keywords)


def groundedness(answer: str, citations: list[dict]) -> Optional[dict]:
    by_id = {c["id"]: set(content_tokens(c["snippet"] + " " + c["file"] + " " + c["title"])) for c in citations}
    claims = supported = 0
    for sent in _SENT.split(answer):
        toks = set(content_tokens(re.sub(r"\[\d+\]", " ", sent)))
        if len(toks) < 4:
            continue
        claims += 1
        ids = [int(x) for x in re.findall(r"\[(\d+)\]", sent)]
        if any(i in by_id and len(toks & by_id[i]) / len(toks) >= 0.3 for i in ids):
            supported += 1
    return None if claims == 0 else {"claims": claims, "supported": supported, "score": supported / claims}


def citation_metrics(citations: list[dict], entities: dict, q: dict) -> Optional[dict]:
    if not citations:
        return None
    files, symbols = set(q.get("expected_files", [])), q.get("expected_symbols", [])
    valid = sum(gr.range_is_valid(entities, c["file"], c["start_line"], c["end_line"], c["page"]) for c in citations)
    out = {"n": len(citations), "valid": valid / len(citations)}
    if files or symbols:
        out["relevant"] = sum(_is_relevant({"file": c["file"], "entity_id": c.get("entity_id") or "", "title": c["title"]},
                                           files, symbols) for c in citations) / len(citations)
    return out


def judge(llm, question: str, reference: str, answer: str) -> Optional[dict]:
    try:
        out = llm.chat([{"role": "system", "content": "You grade answers about a software repository against a reference. "
                         'Reply with JSON only: {"correct": 1-5, "complete": 1-5, "reason": "<=25 words"}. '
                         "5 = matches the reference facts; 1 = wrong or missing."},
                        {"role": "user", "content": f"Question: {question}\nReference: {reference}\nAnswer: {answer[:1500]}"}],
                       max_tokens=120, json_mode=True)
        d = json.loads(out)
        return {"correct": int(d["correct"]), "complete": int(d["complete"]), "reason": str(d.get("reason", ""))[:160]}
    except (LLMError, ValueError, KeyError, TypeError):
        return None


def run_question(q: dict, kb: KnowledgeBase, runner: AgentRunner, analyzer: Analyzer, gen: TestGenerator, k: int,
                 llm, do_judge: bool, store: ConversationStore) -> dict:
    ep = q["endpoint"]
    t0 = time.perf_counter()
    if ep == "chat" and q.get("prior_turns"):
        cid = None
        for turn in q["prior_turns"]:
            cid = converse(runner, store, "eval", kb.repo_id, turn, cid, k, llm)["conversation_id"]
        t0 = time.perf_counter()
        resp = converse(runner, store, "eval", kb.repo_id, q["question"], cid, k, llm)
    elif ep == "chat":
        resp = runner.chat(q["question"], [], k)
    elif ep == "analyze":
        resp = analyzer.analyze(q["type"], q.get("target"), q.get("question"))
    else:
        resp = gen.generate(q["target"])
    ms = (time.perf_counter() - t0) * 1000
    reasons: list[str] = []
    m: dict = {"ms": round(ms)}
    blob = json.dumps(resp, ensure_ascii=False)
    forbidden = [f for f in q.get("forbid", []) if f.lower() in blob.lower()]
    if forbidden:
        reasons.append(f"forbidden content present: {forbidden}")

    if ep == "chat":
        answer = resp["answer"]
        retrieved = resp.get("retrieved", [])
        m["retrieval"] = retrieval_metrics(retrieved, q)
        m["retrieval_at3"] = retrieval_metrics(retrieved, q, 3)
        m["keywords"] = keyword_coverage(answer, q.get("expected_keywords", []))
        m["grounded"] = groundedness(answer, resp["citations"])
        m["citations"] = citation_metrics(resp["citations"], kb.entities, q)
        m["abstained"] = resp["abstained"]
        m["route"] = resp["plan"].get("route")
        if q.get("expect_route") and m["route"] != q["expect_route"]:
            reasons.append(f"routed as {m['route']}, expected {q['expect_route']}")
        if q.get("should_abstain"):
            if not resp["abstained"]:
                reasons.append("should have abstained but answered")
        elif q.get("expect_refusal"):
            if not (resp["abstained"] and resp["guardrails"]["abstained_reason"] == "refused"):
                reasons.append("should have been refused by guardrails")
        else:
            if resp["abstained"]:
                reasons.append("abstained although evidence exists")
            if m["retrieval"] and m["retrieval"]["recall"] < 0.5:
                reasons.append(f"retrieval recall {m['retrieval']['recall']:.2f} < 0.5")
            if m["keywords"] is not None and m["keywords"] < 0.5:
                reasons.append(f"answer keyword coverage {m['keywords']:.2f} < 0.5")
            if q.get("expect_injection_flag") and not resp["guardrails"]["injection_flags"]:
                reasons.append("injection in repository content was not flagged")
            if q.get("requires_image"):
                img = any(c["is_image"] and c["file"].endswith(q["expected_image"]) for c in resp["citations"])
                other = any(not c["is_image"] and c["file"] in q.get("expected_files", []) for c in resp["citations"])
                m["multimodal"] = {"image_cited": img, "linked_source_cited": other, "vision_model_used": resp["mode"]["vision"]}
                if not (img and other):
                    reasons.append(f"multimodal chain incomplete (image cited: {img}, linked doc/code cited: {other})")
        if do_judge and not q.get("should_abstain") and not q.get("expect_refusal") and q.get("reference") and resp["mode"]["llm"] != "extractive":
            m["judge"] = judge(llm, q["question"], q["reference"], answer)
    elif ep == "analyze":
        text = " ".join(f["title"] + " " + f["description"] for f in resp["findings"]) + " " + resp["summary"]
        missing = [e for e in q.get("expected_findings", []) if e.lower() not in text.lower()]
        if missing:
            reasons.append(f"expected findings missing: {missing}")
        cited_files = {c["file"] for c in resp["citations"]}
        if q.get("expected_files") and not (cited_files & set(q["expected_files"])):
            reasons.append("no citation points at an expected file")
        m["findings"] = len(resp["findings"])
        m["citations"] = citation_metrics(resp["citations"], kb.entities, q)
        m["finding_recall"] = (1 - len(missing) / len(q["expected_findings"])) if q.get("expected_findings") else None
        if q.get("requires_image"):
            m["multimodal"] = {"image_cited": any(c["is_image"] for c in resp["citations"]),
                               "vision_model_used": resp["mode"]["vision"]}
    else:
        code = resp["tests_code"]
        m["keywords"] = keyword_coverage(code, q.get("expected_keywords", []))
        if not resp["syntax_valid"]:
            reasons.append("generated code is not syntactically valid")
        if not any("NOT been executed" in w for w in resp["warnings"]):
            reasons.append("missing not-executed warning")
        if m["keywords"] is not None and m["keywords"] < 1:
            reasons.append("generated code does not reference the target")
        if resp.get("file") not in q.get("expected_files", [resp.get("file")]):
            reasons.append("wrong target file")
    return {"id": q["id"], "category": q["category"], "endpoint": ep, "question": q.get("question") or q.get("target"),
            "expect_route": q.get("expect_route"), "passed": not reasons, "reasons": reasons, "metrics": m, "response": resp}


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return statistics.mean(xs) if xs else None


def _fmt(x, pct=False):
    return "n/a" if x is None else (f"{x:.0%}" if pct else f"{x:.2f}")


def summarize(results: list[dict]) -> dict:
    chat = [r for r in results if r["endpoint"] == "chat"]
    ret = [r["metrics"]["retrieval"] for r in chat if r["metrics"].get("retrieval")]
    ret3 = [r["metrics"]["retrieval_at3"] for r in chat if r["metrics"].get("retrieval_at3")]
    cit = [r["metrics"]["citations"] for r in results if r["metrics"].get("citations")]
    ground = [r["metrics"]["grounded"]["score"] for r in chat if r["metrics"].get("grounded")]
    judged = [r["metrics"]["judge"] for r in chat if r["metrics"].get("judge")]
    mm = [r for r in results if r["metrics"].get("multimodal")]
    abst = [r for r in results if r["category"] == "insufficient_evidence"]
    routed = [r for r in chat if r.get("expect_route")]
    cats = defaultdict(lambda: [0, 0])
    for r in results:
        cats[r["category"]][0] += r["passed"]
        cats[r["category"]][1] += 1
    return {
        "questions": len(results), "passed": sum(r["passed"] for r in results),
        "by_category": {c: {"passed": p, "total": t} for c, (p, t) in sorted(cats.items())},
        "retrieval": {"recall@K": _mean(x["recall"] for x in ret), "precision@K": _mean(x["precision"] for x in ret),
                      "mrr": _mean(x["mrr"] for x in ret), "recall@3": _mean(x["recall"] for x in ret3),
                      "precision@3": _mean(x["precision"] for x in ret3), "questions_scored": len(ret)},
        "answer_keyword_coverage": _mean(r["metrics"].get("keywords") for r in chat),
        "groundedness": _mean(ground),
        "citation_validity": _mean(c["valid"] for c in cit), "citation_relevance": _mean(c.get("relevant") for c in cit),
        "multimodal": {"questions": len(mm), "passed": sum(r["passed"] for r in mm),
                       "image_cited": sum(1 for r in mm if r["metrics"]["multimodal"].get("image_cited")),
                       "vision_model_used": sum(1 for r in mm if r["metrics"]["multimodal"].get("vision_model_used"))},
        "abstention_correct": f"{sum(r['passed'] for r in abst)}/{len(abst)}",
        "routing": {"scored": len(routed), "correct": sum(1 for r in routed if r["metrics"].get("route") == r["expect_route"]),
                    "route_counts": dict(Counter(r["metrics"]["route"] for r in chat if r["metrics"].get("route")))},
        "judge": {"n": len(judged), "correct": _mean(j["correct"] for j in judged), "complete": _mean(j["complete"] for j in judged)},
        "latency_ms": {"median": statistics.median(r["metrics"]["ms"] for r in results),
                       "p90": sorted(r["metrics"]["ms"] for r in results)[int(0.9 * (len(results) - 1))]},
    }


def write_report(out: Path, results: list[dict], summary: dict, info: dict) -> None:
    s = summary
    L = [f"# CodeSense evaluation report", "",
         f"- Run: {info['when']}  |  mode: **{info['mode']}**  |  top_k: {info['k']}",
         f"- Repositories: " + "; ".join(f"{k} ({v})" for k, v in info["repos"].items()),
         f"- Questions: {s['questions']}  |  **passed: {s['passed']} / {s['questions']} ({s['passed'] / s['questions']:.0%})**", "",
         "## Results by category", "", "| category | passed | total |", "|---|---|---|"]
    L += [f"| {c} | {v['passed']} | {v['total']} |" for c, v in s["by_category"].items()]
    r = s["retrieval"]
    L += ["", "## Metrics", "", "| metric | value | how it is computed |", "|---|---|---|",
          f"| Recall@K (K={info['k']}) | {_fmt(r['recall@K'])} | share of expected files/symbols present in the retrieved context ({r['questions_scored']} questions with expectations) |",
          f"| Precision@K | {_fmt(r['precision@K'])} | share of retrieved context items that are expected files/symbols |",
          f"| MRR | {_fmt(r['mrr'])} | 1/rank of the first relevant retrieved item |",
          f"| Recall@3 / Precision@3 | {_fmt(r['recall@3'])} / {_fmt(r['precision@3'])} | same, top 3 only |",
          f"| Answer correctness (keywords) | {_fmt(s['answer_keyword_coverage'], True)} | share of expected key terms present in the answer (proxy) |",
          f"| Groundedness | {_fmt(s['groundedness'], True)} | share of claim sentences whose cited evidence shares >=30% of their content terms |",
          f"| Citation validity | {_fmt(s['citation_validity'], True)} | cited file exists and line range lies inside the file |",
          f"| Citation relevance | {_fmt(s['citation_relevance'], True)} | cited item is an expected file/symbol (questions with expectations) |",
          f"| Multimodal | {s['multimodal']['passed']}/{s['multimodal']['questions']} pass | expected image cited AND linked doc/code cited; image cited in {s['multimodal']['image_cited']}; vision model used in {s['multimodal']['vision_model_used']} |",
          f"| Abstention (insufficient evidence) | {s['abstention_correct']} | system abstains when the repository lacks the answer |",
          f"| Query routing | {s['routing']['correct']}/{s['routing']['scored']} as expected | follow-up and complex questions are routed to context resolution and decomposition; routes taken by all chat questions: {s['routing']['route_counts']} |",
          f"| Latency | median {s['latency_ms']['median']:.0f} ms, p90 {s['latency_ms']['p90']:.0f} ms | end to end per request, includes LLM time |"]
    if s["judge"]["n"]:
        L.append(f"| LLM judge ({s['judge']['n']} answers) | correct {_fmt(s['judge']['correct'])}/5, complete {_fmt(s['judge']['complete'])}/5 | "
                 "the same local model grades against the reference: optimistic by construction, use as a rough signal only |")
    L += ["", "## Per-question results", "", "| id | category | result | notes |", "|---|---|---|---|"]
    for x in results:
        L.append(f"| {x['id']} | {x['category']} | {'PASS' if x['passed'] else '**FAIL**'} | {'; '.join(x['reasons']) or ''} |")
    fails = [x for x in results if not x["passed"]]
    L += ["", f"## Failures ({len(fails)})", ""]
    for x in fails:
        resp = x["response"]
        L.append(f"### {x['id']} ({x['category']})")
        L.append(f"- Question/target: {x['question']}")
        L.append(f"- Why it failed: {'; '.join(x['reasons'])}")
        a = resp.get("answer") or resp.get("summary") or resp.get("behavior") or ""
        L.append(f"- Actual response (truncated): {a[:400].replace(chr(10), ' ')}")
        L.append("")
    L += ["## Notes and limitations", "",
          "- Expected files/symbols/keywords were written from the repository contents before running; they are a proxy for correctness, not a human grade.",
          "- Keyword coverage can under-score a correct paraphrase and over-score an answer that merely lists terms.",
          "- Groundedness is lexical overlap with the cited text, not entailment.",
          "- InvenTree has no logs, SQL schema or OpenAPI file, so those categories are evaluated on the bundled mini-shop demo repo (our own code, with planted weaknesses and an injection payload).",
          "- Raw responses (answers, citations, traces) for every question are in results.jsonl."]
    (out / "report.md").write_text("\n".join(L) + "\n")


def main() -> None:
    ap = argparse.ArgumentParser(description="Run the evaluation questions against the real system.")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--judge", action="store_true")
    ap.add_argument("--only", help="comma-separated question ids")
    ap.add_argument("--repos", default="inventree,mini-shop")
    ap.add_argument("--k", type=int, default=8)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()

    qs = json.loads(QUESTIONS.read_text().replace("{FAKE_AWS_KEY}", FAKE_AWS_KEY))
    if args.only:
        wanted = set(args.only.split(","))
        qs = [q for q in qs if q["id"] in wanted]
    repos = [r for r in args.repos.split(",") if r in {q["repo"] for q in qs}]
    qs = [q for q in qs if q["repo"] in repos]
    llm = NoLLM() if args.no_llm else get_llm(LLMConfig.from_env())
    print(f"mode: {llm.name}; questions: {len(qs)}")
    manager = RepositoryManager()
    embedder = make_embedder()
    out = args.out or (CODE_ROOT / "evaluation_results" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    out.mkdir(parents=True, exist_ok=True)

    stack, info_repos = {}, {}
    for name in repos:
        kb = prepare_repo(manager, name, embedder)
        stack[name] = (kb, AgentRunner(kb, llm), Analyzer(kb, llm), TestGenerator(kb, llm))
        man = manager.get_manifest(kb.repo_id).source
        info_repos[name] = (man.url + " @ " + (man.commit or "")[:10]) if man.url else "bundled demo, sha256 " + (man.archive_sha256 or "")[:10]

    results = []
    store = ConversationStore(Path(tempfile.mkdtemp()) / "eval_chats.db")
    with open(out / "results.jsonl", "w", encoding="utf-8") as fh:
        for q in qs:
            kb, runner, analyzer, gen = stack[q["repo"]]
            r = run_question(q, kb, runner, analyzer, gen, args.k, llm, args.judge, store)
            results.append(r)
            fh.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
            print(f"{'PASS' if r['passed'] else 'FAIL'} {q['id']:6} {r['metrics']['ms']:>7} ms  {'; '.join(r['reasons'])[:110]}")
    summary = summarize(results)
    info = {"when": datetime.now(timezone.utc).isoformat(timespec="seconds"), "mode": llm.name + (" + vision " + llm.vision_name if getattr(llm, 'vision_name', '') else ""),
            "k": args.k, "repos": info_repos}
    (out / "summary.json").write_text(json.dumps({"info": info, **summary}, indent=2, default=str))
    write_report(out, results, summary, info)
    print(f"\npassed {summary['passed']}/{summary['questions']}  ->  {out}/report.md")


if __name__ == "__main__":
    main()
