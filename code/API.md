# CodeSense REST API

Interactive docs (Swagger UI) are served at `/docs` and the OpenAPI document at `/openapi.json` when the API is running
(`python -m codesense.api`, default http://localhost:8000). `B` below is the base URL.

| Method and endpoint | Auth | Purpose |
|---|---|---|
| POST /api/auth/register, /login, /logout; GET /api/auth/me | - / token | users, JWT access tokens, logout (revokes the token) |
| POST /api/repository/ingest | token | start ingestion of a GitHub URL (JSON) or a ZIP (multipart `file`) |
| GET /api/repository/{repo_id}/status | token | ingestion / parsing / indexing state and errors |
| POST /api/chat | token | agentic, evidence-backed answer with citations; saved conversation memory; query routing (simple / follow-up / complex) |
| GET /api/conversations, GET /api/conversations/{id}, DELETE /api/conversations/{id} | token | list, read and delete saved conversations |
| POST /api/analyze | token | impact, security, log root cause, architecture-vs-code consistency |
| POST /api/generate-tests | token | suggested unit tests (never executed) |
| GET /api/repositories, /api/repository/{id}/file, /api/repository/{id}/image, /api/health | token / none | supporting endpoints used by the UI |

Status codes: 200/201/202 success; 400 unsupported source or unusable archive; 401 missing/invalid/expired/revoked token;
404 unknown repository, file, conversation (also for other users' repositories and conversations); 409 repository not ready or
username taken; 413 upload too large; 415 not a text file / not an image; 422 validation error; 429 login lock-out or rate
limit reached (with a `Retry-After` header); 502 git fetch failed. All errors are JSON `{"detail": "..."}`. The examples below
are real responses from a running server (long values shortened).

### POST /api/auth/register

Username 3-40 characters (letters, digits, `_ . -`), password 8-128 characters. Passwords are stored as argon2 hashes. Registration is limited to 10 per hour per IP address.

Request
```
curl -X POST $B/api/auth/register -H "Content-Type: application/json" -d '{"username":"alice","password":"correct-horse-battery"}'
```
Response
```
HTTP 201
{
  "username": "alice"
}
```

### POST /api/auth/login

Use the token as `Authorization: Bearer <token>`. `expires_in` is in seconds. Five failed attempts lock the username for 5 minutes (429).

Request
```
curl -X POST $B/api/auth/login -H "Content-Type: application/json" -d '{"username":"alice","password":"..."}'
```
Response
```
HTTP 200
{
  "access_token": "eyJhbGciOiJIUzI1NiIsInR5\u2026(JWT)",
  "token_type": "bearer",
  "expires_in": 3600
}
```

### POST /api/repository/ingest  (ZIP upload)

Asynchronous: returns at once; poll the status endpoint. For GitHub send JSON `{"github_url": "https://github.com/inventree/InvenTree", "ref": "optional branch/tag/sha"}`. Limited to 5 ingestions per hour per user.

Request
```
curl -X POST $B/api/repository/ingest -H "Authorization: Bearer $TOKEN" -F file=@mini-shop.zip
```
Response
```
HTTP 202
{
  "repo_id": "d51a9cfdc5bb",
  "state": "queued"
}
```

### GET /api/repository/{repo_id}/status

States: queued, fetching, filtering, repository_ready, parsing, parsed, normalized, indexing, ready, failed. Only `ready` repositories can be queried.

Request
```
curl $B/api/repository/$ID/status -H "Authorization: Bearer $TOKEN"
```
Response
```
HTTP 200
{
  "repo_id": "d51a9cfdc5bb",
  "state": "ready",
  "message": "Repository is indexed and ready for questions.",
  "created_at": "2026-12-07T09:53:06+00:00",
  "updated_at": "2026-12-07T09:53:06+00:00",
  "errors": [],
  "warnings": [],
  "summary": {
    "files": 17,
    "total_bytes": 8158,
    "by_category": {
      "doc_config": 1,
      "api_spec": 1,
      "source_code": 11,
      "sql": 1,
      "image": 1,
      "log": 1,
      "test_report": 1
    },
    "skipped": {},
    "license_hint": null,
    "commit": null,
    "parsing": {
      "files": 17,
      "files_with_errors": 0,
      "chunks": 62,
      "chunks_by_kind": {
        "doc_section": 4,
        "api_info": 1,
        "api_endpoint": 4,
        "api_schema": 1,
        "function": 7,
        "module_code": 11,
        "class": 9,
        "method": 12,
        "sql_table": 4,
        "sql_statement": 1,
        "image": 1,
        "log_summary": 1,
        "log_window": 1,
        "log_error": 2,
        "test_summary": 1,
        "test_failure": 1,
        "test_suite": 1
      },
      "symbols": 39,
      "refs_by_kind": {
        "image": 1,
        "schema_ref": 1,
        "import": 10,
        "call": 27,
        "inherits": 2,
        "foreign_key": 3,
        "index_on": 1,
        "stack_frame": 5,
        "test_ref": 1
      },
      "parsers": {
        "markdown_sections": 1,
        "openapi": 1,
        "python_ast": 11,
        "sql_statements": 1,
        "image_meta": 1,
        "log_events": 1,
        "junit_xml": 1
      }
    },
    "normalization": {
      "entities": 70,
      "entities_by_type": {
        "directory": 7,
        "file": 17,
        "endpoint": 4,
        "schema": 1,
        "function": 7,
        "class": 9,
        "method": 12,
        "table": 4,
        "index": 1,
        "log_event": 2,
        "test_case": 1,
        "external_module": 5
      },
      "relationships": 105,
      "relationships_by_type": {
        "CONTAINS": 62,
        "IMPORTS": 10,
        "CALLS": 8,
        "REFERENCES_IMAGE": 1,
        "DEPICTS": 3,
        "MENTIONS": 5,
        "FOREIGN_KEY": 3,
        "INDEX_ON": 1,
        "USES_SCHEMA": 1,
        "IMPLEMENTS": 3,
        "MAPS_TO": 2,
        "FAILS_AT": 5,
        "RESULT_FOR": 1
      },
      "chunks": 62,
      "unresolved": {
        "inherits_unresolved": 2,
        "calls_unresolved": 19,
        "endpoints_unmatched": 1
      },
      "resolved": {
        "imports_resolved": 10,
        "calls_resolved": 8,
        "frames_resolved": 5
      }
    },
    "index": {
      "chunks": 62,
      "entities": 70,
      "graph": {
        "nodes": 70,
        "edges": 105,
        "edges_by_type": {
          "CONTAINS": 62,
          "REFERENCES_IMAGE": 1,
          "MENTIONS": 5,
          "IMPORTS": 10,
          "DEPICTS": 3,
          "USES_SCHEMA": 1,
          "CALLS": 8,
          "IMPLEMENTS": 3,
          "MAPS_TO": 2,
          "FOREIGN_KEY": 3,
          "INDEX_ON": 1,
          "FAILS_AT": 5,
          "RESULT_FOR": 1
        }
      },
      "bm25_cached": false,
      "bm25_seconds": 0.0,
      "total_seconds": 0.01
    }
  }
}
```

### POST /api/chat  (first message: simple question, new conversation)

Omit `conversation_id` to start a new conversation; the response returns one. `plan.route` is `simple`, so the question was retrieved directly. `citations[].id` are the `[n]` markers in `answer`; `trace.request_id` identifies the request in the trace file. Lists are shortened to 2 items here. Limited to 30 chat requests per minute per user.

Request
```
curl -X POST $B/api/chat -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"repo_id": "d51a9cfdc5bb", "question": "How does OrderService.create_order work?"}'
```
Response
```
HTTP 200
{
  "answer": "1. `OrderService.create_order` is called with `user_id` and `items` [1].\n2. For each item in `items`, `InventoryService.reserve` is invoked to reserve stock [1].\n3. A new\u2026",
  "citations": [
    {
      "id": 1,
      "file": "app/services.py",
      "kind": "method",
      "title": "OrderService.create_order",
      "start_line": 12,
      "end_line": 17,
      "page": null,
      "snippet": "    def create_order(self, user_id: int, items: list) -> int:\n        \"\"\"Reserve stock for every item, then insert the order row and return its id.\"\"\"\n        for item in\u2026",
      "score": 1.088,
      "sources": [
        "bm25",
        "entity"
      ],
      "entity_id": "method:app/services.py:OrderService.create_order",
      "is_image": false
    }
  ],
  "confidence": {
    "score": 0.87,
    "label": "high",
    "reasons": [
      "question-term coverage in evidence: 100%",
      "top evidence score: 1.09",
      "\u2026"
    ]
  },
  "limitations": [
    "Some call/dependency links are heuristic (medium/low confidence)."
  ],
  "abstained": false,
  "plan": {
    "intent": "flow_trace",
    "entities": [
      "OrderService.create_order",
      "OrderService",
      "\u2026"
    ],
    "steps": [
      "entity_lookup",
      "search_keyword",
      "\u2026"
    ],
    "filters": {},
    "iterations": 1,
    "route": "simple",
    "route_reasons": [
      "standalone single question: retrieved directly"
    ],
    "resolved_question": null,
    "rewritten_query": null,
    "sub_questions": []
  },
  "trace": {
    "request_id": "8c6d8f1948fa",
    "spans": [
      {
        "name": "validate",
        "ms": 0.2,
        "info": {
          "flags": []
        }
      },
      {
        "name": "route",
        "ms": 0.1,
        "info": {
          "route": "simple",
          "reasons": [
            "standalone single question: retrieved directly"
          ],
          "standalone": "How does OrderService.create_order work?",
          "rewritten": "",
          "sub_questions": []
        }
      },
      "\u2026"
    ],
    "tool_calls": [
      {
        "tool": "entity_lookup",
        "args": {
          "names": [
            "OrderService.create_order",
            "OrderService",
            "\u2026"
          ]
        },
        "results": 6,
        "ms": 0.1
      },
      {
        "tool": "search_keyword",
        "args": {
          "query": "How does OrderService.create_order work?",
          "k": 20,
          "filters": {}
        },
        "results": 20,
        "ms": 0.2
      },
      "\u2026"
    ],
    "total_ms": 660.2,
    "llm_calls": 1
  },
  "guardrails": {
    "input_flags": [],
    "injection_flags": [],
    "redactions": 0,
    "invalid_citations_removed": 0,
    "unverified_links_removed": 0,
    "unverified_commands_removed": 0,
    "abstained_reason": null
  },
  "mode": {
    "llm": "qwen3-coder:30b",
    "vision": false
  },
  "conversation_id": "98c044aef3ba4fbb",
  "memory": {
    "summary_used": false,
    "recent_messages_sent": 0,
    "folded_messages": 0,
    "total_messages_before": 0
  }
}
```

### POST /api/chat  (follow-up in the same conversation)

Sending the `conversation_id` continues the saved conversation. `plan.route` is `follow_up` and `plan.resolved_question` is the standalone question used for retrieval; `memory` shows what was sent to the model (last messages + summary).

Request
```
curl -X POST $B/api/chat -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"repo_id": "d51a9cfdc5bb", "question": "And what happens when stock is too low?", "conversation_id": "98c044aef3ba4fbb"}'
```
Response
```
HTTP 200
{
  "answer": "When `InventoryService.reserve` is called by `OrderService.create_order` and there is insufficient stock, it raises an `InsufficientStockError` [1]. This exception propag\u2026",
  "citations": [
    {
      "id": 1,
      "file": "app/inventory.py",
      "kind": "method",
      "title": "InventoryService.reserve",
      "start_line": 14,
      "end_line": 20,
      "page": null,
      "snippet": "    def reserve(self, sku: str, quantity: int) -> None:\n        \"\"\"Reserve stock for an order; raises InsufficientStockError when stock is too low.\"\"\"\n        cur = self.\u2026",
      "score": 0.763,
      "sources": [
        "bm25",
        "entity"
      ],
      "entity_id": "method:app/inventory.py:InventoryService.reserve",
      "is_image": false
    },
    {
      "id": 2,
      "file": "app/services.py",
      "kind": "method",
      "title": "OrderService.create_order",
      "start_line": 12,
      "end_line": 17,
      "page": null,
      "snippet": "    def create_order(self, user_id: int, items: list) -> int:\n        \"\"\"Reserve stock for every item, then insert the order row and return its id.\"\"\"\n        for item in\u2026",
      "score": 0.748,
      "sources": [
        "bm25",
        "entity"
      ],
      "entity_id": "method:app/services.py:OrderService.create_order",
      "is_image": false
    }
  ],
  "confidence": {
    "score": 0.65,
    "label": "medium",
    "reasons": [
      "question-term coverage in evidence: 53%",
      "top evidence score: 0.76",
      "\u2026"
    ]
  },
  "limitations": [
    "Only part of the question's terms appear in the repository evidence; the answer may be incomplete."
  ],
  "abstained": false,
  "plan": {
    "intent": "general",
    "entities": [
      "OrderService.create_order",
      "InventoryService.reserve",
      "\u2026"
    ],
    "steps": [
      "entity_lookup",
      "search_keyword",
      "\u2026"
    ],
    "filters": {},
    "iterations": 1,
    "route": "follow_up",
    "route_reasons": [
      "starts with a continuation phrase"
    ],
    "resolved_question": "What happens in OrderService.create_order when InventoryService.reserve fails due to insufficient stock?",
    "rewritten_query": null,
    "sub_questions": []
  },
  "trace": {
    "request_id": "f1d4de981106",
    "spans": [
      {
        "name": "validate",
        "ms": 0.1,
        "info": {
          "flags": []
        }
      },
      {
        "name": "route",
        "ms": 298.7,
        "info": {
          "route": "follow_up",
          "reasons": [
            "starts with a continuation phrase"
          ],
          "standalone": "What happens in OrderService.create_order when InventoryService.reserve fails due to insufficient stock?",
          "rewritten": "",
          "sub_questions": []
        }
      },
      "\u2026"
    ],
    "tool_calls": [
      {
        "tool": "entity_lookup",
        "args": {
          "names": [
            "OrderService.create_order",
            "InventoryService.reserve",
            "\u2026"
          ]
        },
        "results": 9,
        "ms": 0.1
      },
      {
        "tool": "search_keyword",
        "args": {
          "query": "What happens in OrderService.create_order when InventoryService.reserve fails due to insufficient stock?",
          "k": 20,
          "filters": {}
        },
        "results": 20,
        "ms": 0.2
      },
      "\u2026"
    ],
    "total_ms": 942.2,
    "llm_calls": 2
  },
  "guardrails": {
    "input_flags": [],
    "injection_flags": [],
    "redactions": 0,
    "invalid_citations_removed": 0,
    "unverified_links_removed": 0,
    "unverified_commands_removed": 0,
    "abstained_reason": null
  },
  "mode": {
    "llm": "qwen3-coder:30b",
    "vision": false
  },
  "conversation_id": "98c044aef3ba4fbb",
  "memory": {
    "summary_used": false,
    "recent_messages_sent": 2,
    "folded_messages": 0,
    "total_messages_before": 2
  }
}
```

### POST /api/chat  (complex question: rewritten and decomposed)

`plan.route` is `complex`; `plan.rewritten_query` and `plan.sub_questions` show the rewrite and the decomposition; each sub-question had its own retrieval.

Request
```
curl -X POST $B/api/chat -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"repo_id": "d51a9cfdc5bb", "question": "Why did POST /orders fail in the log, which function raised the error, and which spec endpoint documents that route?"}'
```
Response
```
HTTP 200
{
  "answer": "1. **Why did the POST /orders endpoint fail in the log?**  \n   The endpoint failed because there was insufficient stock for the SKU `SKU-1042` when trying to reserve inve\u2026",
  "citations": [
    {
      "id": 1,
      "file": "logs/app.log",
      "kind": "log_error",
      "title": "app.inventory.InsufficientStockError: not enough stock for SKU-N",
      "start_line": 2,
      "end_line": 10,
      "page": null,
      "snippet": "2024-05-01 10:00:07,300 ERROR app.main POST /orders failed for user 7\nTraceback (most recent call last):\n  File \"/srv/mini-shop/app/main.py\", line 23, in create_order\n   \u2026",
      "score": 0.585,
      "sources": [
        "bm25",
        "log_analysis"
      ],
      "entity_id": "log_event:logs/app.log:2",
      "is_image": false
    },
    {
      "id": 3,
      "file": "app/main.py",
      "kind": "function",
      "title": "create_order",
      "start_line": 21,
      "end_line": 24,
      "page": null,
      "snippet": "@router.post(\"/orders\")\ndef create_order(body: dict):\n    order_id = service.create_order(body[\"user_id\"], body[\"items\"])\n    return {\"order_id\": order_id}",
      "score": 0.387,
      "sources": [
        "bm25",
        "log_analysis"
      ],
      "entity_id": "function:app/main.py:create_order",
      "is_image": false
    },
    "\u2026"
  ],
  "confidence": {
    "score": 0.59,
    "label": "medium",
    "reasons": [
      "question-term coverage in evidence: 39%",
      "top evidence score: 0.58",
      "\u2026"
    ]
  },
  "limitations": [
    "Only part of the question's terms appear in the repository evidence; the answer may be incomplete."
  ],
  "abstained": false,
  "plan": {
    "intent": "log_investigation",
    "entities": [],
    "steps": [
      "log_analysis",
      "search_keyword",
      "\u2026"
    ],
    "filters": {},
    "iterations": 1,
    "route": "complex",
    "route_reasons": [
      "3 question words (several asks)"
    ],
    "resolved_question": null,
    "rewritten_query": "Analyze the log to determine why the POST /orders endpoint failed, identify which function triggered the error, and find the specification endpoint that documents this ro\u2026",
    "sub_questions": [
      "Why did the POST /orders endpoint fail in the log?",
      "Which specific function raised the error for POST /orders?",
      "\u2026"
    ]
  },
  "trace": {
    "request_id": "2b04cac946fd",
    "spans": [
      {
        "name": "validate",
        "ms": 0.5,
        "info": {
          "flags": []
        }
      },
      {
        "name": "route",
        "ms": 762.0,
        "info": {
          "route": "complex",
          "reasons": [
            "3 question words (several asks)"
          ],
          "standalone": "Why did POST /orders fail in the log, which function raised the error, and which spec endpoint documents that route?",
          "rewritten": "Analyze the log to determine why the POST /orders endpoint failed, identify which function triggered the error, and find the specification endpoint that documents this ro\u2026",
          "sub_questions": [
            "Why did the POST /orders endpoint fail in the log?",
            "Which specific function raised the error for POST /orders?",
            "\u2026"
          ]
        }
      },
      "\u2026"
    ],
    "tool_calls": [
      {
        "tool": "log_analysis",
        "args": {
          "query": "Why did POST /orders fail in the log, which function raised the error, and which spec endpoint documents that route?",
          "k": 6
        },
        "results": 9,
        "ms": 0.2
      },
      {
        "tool": "log_analysis",
        "args": {
          "query": "Why did the POST /orders endpoint fail in the log?",
          "k": 6
        },
        "results": 9,
        "ms": 0.1
      },
      "\u2026"
    ],
    "total_ms": 2754.0,
    "llm_calls": 2
  },
  "guardrails": {
    "input_flags": [],
    "injection_flags": [],
    "redactions": 0,
    "invalid_citations_removed": 0,
    "unverified_links_removed": 0,
    "unverified_commands_removed": 0,
    "abstained_reason": null
  },
  "mode": {
    "llm": "qwen3-coder:30b",
    "vision": false
  },
  "conversation_id": "e78364f4371e4948",
  "memory": {
    "summary_used": false,
    "recent_messages_sent": 0,
    "folded_messages": 0,
    "total_messages_before": 0
  }
}
```

### POST /api/chat  (a secret typed into the question)

Secrets in a question are redacted at the entry point (`secret_in_question`); they never reach the model prompt, the search queries, the saved conversation or the trace file. Only the `guardrails` and `plan` parts of the response are shown.

Request
```
curl -X POST $B/api/chat -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"repo_id": "d51a9cfdc5bb", "question": "Is the key AKIA…EXAMPLE or password hunter2hunter2 used by OrderService?"}'
```
Response
```
{
  "guardrails": {
    "input_flags": [
      "secret_in_question"
    ],
    "injection_flags": [],
    "redactions": 0,
    "invalid_citations_removed": 0,
    "unverified_links_removed": 0,
    "unverified_commands_removed": 0,
    "abstained_reason": "model_reported_insufficient"
  },
  "plan (route and resolved question)": {
    "route": "simple",
    "intent": "dependency_lookup"
  }
}
```

### GET /api/conversations

A user's conversations for a repository, newest first.

Request
```
curl -X GET $B/api/conversations?repo_id=d51a9cfdc5bb -H "Authorization: Bearer $TOKEN"
```
Response
```
HTTP 200
[
  {
    "id": "0eb4b2f190c646a5",
    "repo_id": "d51a9cfdc5bb",
    "title": "Is the key [REDACTED] or password [REDACTED] used by OrderSe",
    "created": 1796637191.7313857,
    "updated": 1796637192.9287417,
    "messages": 2
  },
  {
    "id": "e78364f4371e4948",
    "repo_id": "d51a9cfdc5bb",
    "title": "Why did POST /orders fail in the log, which function raised ",
    "created": 1796637188.9520273,
    "updated": 1796637191.7211502,
    "messages": 2
  },
  "\u2026"
]
```

### GET /api/conversations/{id}

Saved messages (assistant messages include the full response: citations, plan, confidence) and the running summary (empty until more than 5 exchanges).

Request
```
curl -X GET $B/api/conversations/98c044aef3ba4fbb -H "Authorization: Bearer $TOKEN"
```
Response
```
HTTP 200
{
  "id": "98c044aef3ba4fbb",
  "repo_id": "d51a9cfdc5bb",
  "title": "How does OrderService.create_order work?",
  "summary": "",
  "messages": [
    {
      "role": "user",
      "content": "How does OrderService.create_order work?",
      "created": 1796637187.9764516,
      "response": null
    },
    {
      "role": "assistant",
      "content": "1. `OrderService.create_order` is called with `user_id` and `items` [1].\n2. For each item in `items`, `InventoryService.reserve` is invoked to reserve stock [1].\n3. A new\u2026",
      "created": 1796637187.9811802,
      "response": {
        "answer": "1. `OrderService.create_order` is called with `user_id` and `items` [1].\n2. For each item in `items`, `InventoryService.reserve` is invoked to reserve stock [1].\n3. A new\u2026",
        "citations": [
          {
            "id": 1,
            "file": "app/services.py",
            "kind": "method",
            "title": "OrderService.create_order",
            "start_line": 12,
            "end_line": 17,
            "page": null,
            "snippet": "    def create_order(self, user_id: int, items: list) -> int:\n        \"\"\"Reserve stock for every item, then insert the order row and return its id.\"\"\"\n        for item in\u2026",
            "score": 1.088,
            "sources": [
              "bm25",
              "entity"
            ],
            "entity_id": "method:app/services.py:OrderService.create_order",
            "is_image": false
          }
        ],
        "confidence": {
          "score": 0.87,
          "label": "high",
          "reasons": [
            "question-term coverage in evidence: 100%",
            "top evidence score: 1.09",
            "\u2026"
          ]
        },
        "limitations": [
          "Some call/dependency links are heuristic (medium/low confidence)."
        ],
        "abstained": false,
        "plan": {
          "intent": "flow_trace",
          "entities": [
            "OrderService.create_order",
            "OrderService",
            "\u2026"
          ],
          "steps": [
            "entity_lookup",
            "search_keyword",
            "\u2026"
          ],
          "filters": {},
          "iterations": 1,
          "route": "simple",
          "route_reasons": [
            "standalone single question: retrieved directly"
          ],
          "resolved_question": null,
          "rewritten_query": null,
          "sub_questions": []
        },
        "guardrails": {
          "input_flags": [],
          "injection_flags": [],
          "redactions": 0,
          "unverified_links_removed": 0,
          "unverified_commands_removed": 0,
          "invalid_citations_removed": 0
        },
        "mode": {
          "llm": "qwen3-coder:30b",
          "vision": false
        },
        "trace": {
          "request_id": "8c6d8f1948fa",
          "spans": [
            {
              "name": "validate",
              "ms": 0.2,
              "info": {
                "flags": []
              }
            },
            {
              "name": "route",
              "ms": 0.1,
              "info": {
                "route": "simple",
                "reasons": [
                  "standalone single question: retrieved directly"
                ],
                "standalone": "How does OrderService.create_order work?",
                "rewritten": "",
                "sub_questions": []
              }
            },
            "\u2026"
          ],
          "tool_calls": [
            {
              "tool": "entity_lookup",
              "args": {
                "names": [
                  "OrderService.create_order",
                  "OrderService",
                  "\u2026"
                ]
              },
              "results": 6,
              "ms": 0.1
            },
            {
              "tool": "search_keyword",
              "args": {
                "query": "How does OrderService.create_order work?",
                "k": 20,
                "filters": {}
              },
              "results": 20,
              "ms": 0.2
            },
            "\u2026"
          ],
          "llm_calls": 1,
          "total_ms": 660.2
        }
      }
    },
    "\u2026"
  ]
}
```

### POST /api/analyze

`type`: `architecture_consistency` (diagram / OpenAPI / SQL vs code), `log_rca`, `security`, `impact`. `target` is a path or symbol; for `log_rca` a stack trace can be pasted in `question`. Analyses and test generation share a limit of 10 requests per minute per user.

Request
```
curl -X POST $B/api/analyze -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"repo_id": "d51a9cfdc5bb", "type": "architecture_consistency", "target": "openapi.yaml"}'
```
Response
```
HTTP 200
{
  "type": "architecture_consistency",
  "summary": "The API implementation matches several endpoints defined in `openapi.yaml`, including POST /orders [1] handled by `create_order` [2], GET /orders/{order_id} [3] by `get_o\u2026",
  "findings": [
    {
      "title": "POST /orders implemented",
      "severity": "info",
      "description": "Handled by `create_order` (app/main.py:21).",
      "evidence": [
        {
          "id": 1,
          "file": "openapi.yaml",
          "kind": "api_endpoint",
          "title": "POST /orders",
          "start_line": 7,
          "end_line": 17,
          "page": null,
          "snippet": "POST /orders\nsummary: Create an order\noperationId: create_order\nrequestBody: application/json -> OrderRequest\nresponses: 201: Order created",
          "score": 1.0,
          "sources": [
            "api_spec"
          ],
          "entity_id": "endpoint:openapi.yaml:POST /orders",
          "is_image": false
        }
      ]
    },
    {
      "title": "GET /orders/{order_id} implemented",
      "severity": "info",
      "description": "Handled by `get_order` (app/main.py:27).",
      "evidence": [
        {
          "id": 3,
          "file": "openapi.yaml",
          "kind": "api_endpoint",
          "title": "GET /orders/{order_id}",
          "start_line": 19,
          "end_line": 24,
          "page": null,
          "snippet": "GET /orders/{order_id}\nsummary: Get an order\noperationId: get_order\nresponses: 200: The order",
          "score": 1.0,
          "sources": [
            "api_spec"
          ],
          "entity_id": "endpoint:openapi.yaml:GET /orders/{order_id}",
          "is_image": false
        }
      ]
    },
    "\u2026"
  ],
  "citations": [
    {
      "id": 1,
      "file": "openapi.yaml",
      "kind": "api_endpoint",
      "title": "POST /orders",
      "start_line": 7,
      "end_line": 17,
      "page": null,
      "snippet": "POST /orders\nsummary: Create an order\noperationId: create_order\nrequestBody: application/json -> OrderRequest\nresponses: 201: Order created",
      "score": 1.0,
      "sources": [
        "api_spec"
      ],
      "entity_id": "endpoint:openapi.yaml:POST /orders",
      "is_image": false
    },
    {
      "id": 2,
      "file": "app/main.py",
      "kind": "function",
      "title": "create_order",
      "start_line": 21,
      "end_line": 24,
      "page": null,
      "snippet": "@router.post(\"/orders\")\ndef create_order(body: dict):\n    order_id = service.create_order(body[\"user_id\"], body[\"items\"])\n    return {\"order_id\": order_id}",
      "score": 1.0,
      "sources": [
        "api_impl"
      ],
      "entity_id": "function:app/main.py:create_order",
      "is_image": false
    },
    "\u2026"
  ],
  "confidence": {
    "score": 0.9,
    "label": "high",
    "reasons": [
      "5 finding(s), 8 cited source(s)"
    ]
  },
  "limitations": [
    "Handlers are matched through Python route decorators and operationId only; router prefixes are not resolved."
  ],
  "trace": {
    "request_id": "c73a6d7444b0",
    "spans": [
      {
        "name": "analyze:architecture_consistency",
        "ms": 0.2,
        "info": {
          "target": "openapi.yaml"
        }
      },
      {
        "name": "llm_summary",
        "ms": 867.1,
        "info": {}
      }
    ],
    "tool_calls": [],
    "total_ms": 870.2,
    "llm_calls": 1
  },
  "guardrails": {
    "input_flags": [],
    "injection_flags": [],
    "redactions": 0,
    "invalid_citations_removed": 0,
    "unverified_links_removed": 0,
    "unverified_commands_removed": 0,
    "abstained_reason": null
  },
  "mode": {
    "llm": "qwen3-coder:30b",
    "vision": false
  }
}
```

### POST /api/generate-tests

The generated code is for review only: it is syntax-checked and scanned for unsafe calls but never executed.

Request
```
curl -X POST $B/api/generate-tests -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"repo_id": "d51a9cfdc5bb", "target": "OrderService.create_order", "framework": "pytest"}'
```
Response
```
HTTP 200
{
  "target": "OrderService.create_order",
  "file": "app/services.py",
  "behavior": "The `OrderService.create_order` method reserves inventory stock for each item in the order before creating a new order record in the database. It takes a user ID and a li\u2026",
  "tests_code": "def test_create_order_success():\n    # Setup\n    db = FakeDb()\n    inventory = FakeInventory()\n    service = OrderService(db, inventory)\n    \n    # Execute\n    order_id =\u2026",
  "framework": "pytest",
  "syntax_valid": true,
  "existing_tests": [
    "TestOrders.test_create_order_out_of_stock"
  ],
  "warnings": [
    "Generated tests are suggestions for review. They have NOT been executed."
  ],
  "citations": [
    {
      "id": 1,
      "file": "app/services.py",
      "kind": "method",
      "title": "OrderService.create_order",
      "start_line": 12,
      "end_line": 17,
      "page": null,
      "snippet": "    def create_order(self, user_id: int, items: list) -> int:\n        \"\"\"Reserve stock for every item, then insert the order row and return its id.\"\"\"\n        for item in\u2026",
      "score": 1.0,
      "sources": [
        "target"
      ],
      "entity_id": "method:app/services.py:OrderService.create_order",
      "is_image": false
    },
    {
      "id": 2,
      "file": "tests/test_orders.py",
      "kind": "method",
      "title": "TestOrders.test_create_order_out_of_stock",
      "start_line": 13,
      "end_line": 15,
      "page": null,
      "snippet": "    def test_create_order_out_of_stock(self):\n        with self.assertRaises(InsufficientStockError):\n            OrderService(FakeDb()).create_order(1, [{\"sku\": \"SKU-104\u2026",
      "score": 0.9,
      "sources": [
        "test_inspect"
      ],
      "entity_id": "method:tests/test_orders.py:TestOrders.test_create_order_out_of_stock",
      "is_image": false
    },
    "\u2026"
  ],
  "mode": {
    "llm": "qwen3-coder:30b"
  }
}
```

### DELETE /api/conversations/{id}

Removes the conversation and all its messages.

Request
```
curl -X DELETE $B/api/conversations/98c044aef3ba4fbb -H "Authorization: Bearer $TOKEN"
```
Response
```
HTTP 200
{
  "status": "deleted"
}
```

### Error examples

```
No token -> HTTP 401 {   "detail": "Not authenticated." }
Bad input -> HTTP 422 {   "detail": [     {       "type": "string_too_short",       "loc": [         "body",         "question"       ],       "msg": "String should have at least 2 characters",       "input": "",       "ctx": {         "min_length": 2       }     }   ] }
Not GitHub -> HTTP 400 {   "detail": "Only public github.com repositories are supported." }
Not your repo -> HTTP 404 {   "detail": "Repository not found." }
Unknown conversation -> HTTP 404 {   "detail": "Conversation not found." }
Rate limit (server started with CODESENSE_RATE_ANALYSIS_PER_MIN=2) -> HTTP 429 {   "detail": "Rate limit reached for analysis requests. Try again in 56 s." } | Retry-After: 56
```
