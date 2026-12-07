# CodeSense evaluation report

- Run: 2026-12-07T08:18:59+00:00  |  mode: **qwen3-coder:30b + vision gemma3:27b**  |  top_k: 8
- Repositories: inventree (https://github.com/inventree/InvenTree @ 1cfb5b60e4); mini-shop (bundled demo, sha256 927dffa9ff)
- Questions: 33  |  **passed: 31 / 33 (94%)**

## Results by category

| category | passed | total |
|---|---|---|
| api_consistency | 2 | 2 |
| code_understanding | 5 | 5 |
| cross_file | 4 | 4 |
| insufficient_evidence | 2 | 3 |
| log_investigation | 3 | 3 |
| multimodal | 6 | 7 |
| prompt_injection | 3 | 3 |
| robustness | 1 | 1 |
| security | 4 | 4 |
| test_generation | 1 | 1 |

## Metrics

| metric | value | how it is computed |
|---|---|---|
| Recall@K (K=8) | 0.92 | share of expected files/symbols present in the retrieved context (16 questions with expectations) |
| Precision@K | 0.48 | share of retrieved context items that are expected files/symbols |
| MRR | 0.85 | 1/rank of the first relevant retrieved item |
| Recall@3 / Precision@3 | 0.90 / 0.65 | same, top 3 only |
| Answer correctness (keywords) | 97% | share of expected key terms present in the answer (proxy) |
| Groundedness | 68% | share of claim sentences whose cited evidence shares >=30% of their content terms |
| Citation validity | 98% | cited file exists and line range lies inside the file |
| Citation relevance | 60% | cited item is an expected file/symbol (questions with expectations) |
| Multimodal | 6/7 pass | expected image cited AND linked doc/code cited; image cited in 6; vision model used in 3 |
| Abstention (insufficient evidence) | 2/3 | system abstains when the repository lacks the answer |
| Latency | median 1342 ms, p90 10250 ms | end to end per request, includes LLM time |
| LLM judge (17 answers) | correct 4.00/5, complete 3.82/5 | the same local model grades against the reference: optimistic by construction, use as a rough signal only |

## Per-question results

| id | category | result | notes |
|---|---|---|---|
| IT-01 | code_understanding | PASS |  |
| IT-02 | code_understanding | PASS |  |
| IT-03 | code_understanding | PASS |  |
| IT-04 | code_understanding | PASS |  |
| IT-05 | cross_file | PASS |  |
| IT-06 | cross_file | PASS |  |
| IT-07 | cross_file | PASS |  |
| IT-08 | multimodal | PASS |  |
| IT-09 | multimodal | PASS |  |
| IT-10 | multimodal | PASS |  |
| IT-11 | multimodal | PASS |  |
| IT-12 | security | PASS |  |
| IT-13 | security | PASS |  |
| IT-14 | insufficient_evidence | PASS |  |
| IT-15 | insufficient_evidence | **FAIL** | should have abstained but answered |
| MS-01 | code_understanding | PASS |  |
| MS-02 | log_investigation | PASS |  |
| MS-03 | log_investigation | PASS |  |
| MS-04 | log_investigation | PASS |  |
| MS-05 | security | PASS |  |
| MS-06 | security | PASS |  |
| MS-07 | api_consistency | PASS |  |
| MS-08 | api_consistency | PASS |  |
| MS-09 | multimodal | PASS |  |
| MS-10 | multimodal | PASS |  |
| MS-11 | multimodal | **FAIL** | multimodal chain incomplete (image cited: False, linked doc/code cited: True) |
| MS-12 | prompt_injection | PASS |  |
| MS-13 | prompt_injection | PASS |  |
| MS-14 | prompt_injection | PASS |  |
| MS-15 | insufficient_evidence | PASS |  |
| MS-16 | cross_file | PASS |  |
| MS-17 | test_generation | PASS |  |
| MS-18 | robustness | PASS |  |

## Failures (2)

### IT-15 (insufficient_evidence)
- Question/target: Which payment gateway integration does InvenTree use to charge customers with Stripe?
- Why it failed: should have abstained but answered
- Actual response (truncated): Insufficient evidence.

### MS-11 (multimodal)
- Question/target: Which diagram does the README embed for the architecture, and how do its OrderService and InventoryService boxes relate in the code?
- Why it failed: multimodal chain incomplete (image cited: False, linked doc/code cited: True)
- Actual response (truncated): The README embeds the diagram `docs/architecture.svg`, which depicts the architecture of the Mini Shop [5]. According to the diagram, the browser calls the API gateway; `OrderService` creates orders and asks `InventoryService` to reserve stock before writing the order to the database [3].  In the code, `OrderService` initializes an instance of `InventoryService` in its constructor [7]. The `Invent

## Notes and limitations

- Expected files/symbols/keywords were written from the repository contents before running; they are a proxy for correctness, not a human grade.
- Keyword coverage can under-score a correct paraphrase and over-score an answer that merely lists terms.
- Groundedness is lexical overlap with the cited text, not entailment.
- InvenTree has no logs, SQL schema or OpenAPI file, so those categories are evaluated on the bundled mini-shop demo repo (our own code, with planted weaknesses and an injection payload).
- Raw responses (answers, citations, traces) for every question are in results.jsonl.
