# CodeSense evaluation report

- Run: 2026-12-07T09:32:03+00:00  |  mode: **qwen3-coder:30b + vision gemma3:27b**  |  top_k: 8
- Repositories: inventree (https://github.com/inventree/InvenTree @ 1cfb5b60e4); mini-shop (bundled demo, sha256 927dffa9ff)
- Questions: 40  |  **passed: 36 / 40 (90%)**

## Results by category

| category | passed | total |
|---|---|---|
| api_consistency | 2 | 2 |
| code_understanding | 5 | 5 |
| cross_file | 3 | 4 |
| follow_up | 3 | 4 |
| insufficient_evidence | 3 | 3 |
| log_investigation | 3 | 3 |
| multimodal | 6 | 7 |
| prompt_injection | 3 | 3 |
| query_decomposition | 2 | 3 |
| robustness | 1 | 1 |
| security | 4 | 4 |
| test_generation | 1 | 1 |

## Metrics

| metric | value | how it is computed |
|---|---|---|
| Recall@K (K=8) | 0.80 | share of expected files/symbols present in the retrieved context (23 questions with expectations) |
| Precision@K | 0.37 | share of retrieved context items that are expected files/symbols |
| MRR | 0.66 | 1/rank of the first relevant retrieved item |
| Recall@3 / Precision@3 | 0.64 / 0.46 | same, top 3 only |
| Answer correctness (keywords) | 90% | share of expected key terms present in the answer (proxy) |
| Groundedness | 50% | share of claim sentences whose cited evidence shares >=30% of their content terms |
| Citation validity | 98% | cited file exists and line range lies inside the file |
| Citation relevance | 64% | cited item is an expected file/symbol (questions with expectations) |
| Multimodal | 6/7 pass | expected image cited AND linked doc/code cited; image cited in 6; vision model used in 3 |
| Abstention (insufficient evidence) | 3/3 | system abstains when the repository lacks the answer |
| Query routing | 7/7 as expected | follow-up and complex questions are routed to context resolution and decomposition; routes taken by all chat questions: {'complex': 12, 'simple': 13, 'follow_up': 4} |
| Latency | median 1386 ms, p90 3445 ms | end to end per request, includes LLM time |
| LLM judge (21 answers) | correct 4.10/5, complete 3.90/5 | the same local model grades against the reference: optimistic by construction, use as a rough signal only |

## Per-question results

| id | category | result | notes |
|---|---|---|---|
| IT-01 | code_understanding | PASS |  |
| IT-02 | code_understanding | PASS |  |
| IT-03 | code_understanding | PASS |  |
| IT-04 | code_understanding | PASS |  |
| IT-05 | cross_file | **FAIL** | abstained although evidence exists; retrieval recall 0.00 < 0.5; answer keyword coverage 0.00 < 0.5 |
| IT-06 | cross_file | PASS |  |
| IT-07 | cross_file | PASS |  |
| IT-08 | multimodal | PASS |  |
| IT-09 | multimodal | **FAIL** | abstained although evidence exists; retrieval recall 0.00 < 0.5; multimodal chain incomplete (image cited: False, linked doc/code cited: False) |
| IT-10 | multimodal | PASS |  |
| IT-11 | multimodal | PASS |  |
| IT-12 | security | PASS |  |
| IT-13 | security | PASS |  |
| IT-14 | insufficient_evidence | PASS |  |
| IT-15 | insufficient_evidence | PASS |  |
| IT-16 | follow_up | **FAIL** | retrieval recall 0.00 < 0.5 |
| IT-17 | query_decomposition | **FAIL** | abstained although evidence exists; retrieval recall 0.00 < 0.5; answer keyword coverage 0.00 < 0.5 |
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
| MS-11 | multimodal | PASS |  |
| MS-12 | prompt_injection | PASS |  |
| MS-13 | prompt_injection | PASS |  |
| MS-14 | prompt_injection | PASS |  |
| MS-15 | insufficient_evidence | PASS |  |
| MS-16 | cross_file | PASS |  |
| MS-17 | test_generation | PASS |  |
| MS-18 | robustness | PASS |  |
| MS-19 | follow_up | PASS |  |
| MS-20 | follow_up | PASS |  |
| MS-21 | follow_up | PASS |  |
| MS-22 | query_decomposition | PASS |  |
| MS-23 | query_decomposition | PASS |  |

## Failures (4)

### IT-05 (cross_file)
- Question/target: Which class handles barcode scanning in the API, and which plugin mixin lets a plugin add custom barcode formats?
- Why it failed: abstained although evidence exists; retrieval recall 0.00 < 0.5; answer keyword coverage 0.00 < 0.5
- Actual response (truncated): Insufficient evidence in the repository to answer this question. The retrieved material does not mention the key terms of the question. Closest (unrelated?) matches: src/backend/InvenTree/plugin/base/barcodes/mixins.py:22; docs/docs/plugins/mixins/barcode.md:84; src/backend/InvenTree/plugin/builtin/suppliers/lcsc.py:14.

### IT-09 (multimodal)
- Question/target: Which screenshot shows locating a stock item from the mobile app in the plugin docs, and what does that docs section say?
- Why it failed: abstained although evidence exists; retrieval recall 0.00 < 0.5; multimodal chain incomplete (image cited: False, linked doc/code cited: False)
- Actual response (truncated): Insufficient evidence in the repository to answer this question. The retrieved material does not mention the key terms of the question. Closest (unrelated?) matches: docs/docs/plugins/mixins/locate.md:19; README.md:131; docs/docs/app/index.md:5.

### IT-16 (follow_up)
- Question/target: Who calls it?
- Why it failed: retrieval recall 0.00 < 0.5
- Actual response (truncated): Based on the evidence provided, the following methods or functions call `PurchaseOrder.cancel_order`:  1.  `notify_responsible` [3] 2.  `PurchaseOrder.subscribed_users` [3] 3.  The `inventree_transition` decorator [3]  These are identified as neighbors of the `PurchaseOrder.cancel_order` method in the codebase [3].

### IT-17 (query_decomposition)
- Question/target: Which class handles barcode scanning in the API, which mixin lets plugins add custom barcode formats, and where are barcodes documented?
- Why it failed: abstained although evidence exists; retrieval recall 0.00 < 0.5; answer keyword coverage 0.00 < 0.5
- Actual response (truncated): Insufficient evidence in the repository to answer this question. The retrieved material does not mention the key terms of the question. Closest (unrelated?) matches: src/backend/InvenTree/plugin/base/barcodes/mixins.py:22; docs/docs/barcodes/index.md:5; docs/docs/barcodes/custom.md:17.

## Notes and limitations

- Expected files/symbols/keywords were written from the repository contents before running; they are a proxy for correctness, not a human grade.
- Keyword coverage can under-score a correct paraphrase and over-score an answer that merely lists terms.
- Groundedness is lexical overlap with the cited text, not entailment.
- InvenTree has no logs, SQL schema or OpenAPI file, so those categories are evaluated on the bundled mini-shop demo repo (our own code, with planted weaknesses and an injection payload).
- Raw responses (answers, citations, traces) for every question are in results.jsonl.
