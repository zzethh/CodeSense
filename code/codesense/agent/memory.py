from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import guardrails as gr
from .llm import LLMError

KEEP_EXCHANGES = int(os.environ.get("CODESENSE_CHAT_WINDOW_EXCHANGES", "5"))
MAX_SUMMARY_CHARS = 1800
MAX_STORED_CHARS = 12000
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
_SENT = re.compile(r"(?<=[.!?])\s+")


def _lock(conv_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(conv_id, threading.Lock())


class ConversationStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY, username TEXT NOT NULL, repo_id TEXT NOT NULL, title TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '', summarized_upto INTEGER NOT NULL DEFAULT 0,
                created REAL NOT NULL, updated REAL NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT, conv_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL,
                meta TEXT NOT NULL DEFAULT '{}', created REAL NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages (conv_id, id)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_conv_user ON conversations (username, repo_id, updated)")

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def create(self, username: str, repo_id: str, title: str = "") -> str:
        conv_id = uuid.uuid4().hex[:16]
        now = time.time()
        with self._db() as db:
            db.execute("INSERT INTO conversations (id, username, repo_id, title, created, updated) VALUES (?,?,?,?,?,?)",
                       (conv_id, username, repo_id, title[:80], now, now))
        return conv_id

    def get(self, conv_id: str, username: str, repo_id: Optional[str] = None) -> Optional[dict]:
        with self._db() as db:
            row = db.execute("SELECT * FROM conversations WHERE id = ? AND username = ?", (conv_id, username)).fetchone()
        if row is None or (repo_id is not None and row["repo_id"] != repo_id):
            return None
        return dict(row)

    def list(self, username: str, repo_id: Optional[str] = None) -> list[dict]:
        q = ("SELECT c.id, c.repo_id, c.title, c.created, c.updated, "
             "(SELECT COUNT(*) FROM messages m WHERE m.conv_id = c.id) AS messages FROM conversations c WHERE c.username = ?")
        args: list = [username]
        if repo_id:
            q += " AND c.repo_id = ?"
            args.append(repo_id)
        with self._db() as db:
            return [dict(r) for r in db.execute(q + " ORDER BY c.updated DESC", args).fetchall()]

    def messages(self, conv_id: str) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT id, role, content, meta, created FROM messages WHERE conv_id = ? ORDER BY id", (conv_id,)).fetchall()
        return [{"id": r["id"], "role": r["role"], "content": r["content"], "meta": json.loads(r["meta"] or "{}"),
                 "created": r["created"]} for r in rows]

    def append(self, conv_id: str, role: str, content: str, meta: Optional[dict] = None) -> None:
        with self._db() as db:
            db.execute("INSERT INTO messages (conv_id, role, content, meta, created) VALUES (?,?,?,?,?)",
                       (conv_id, role, content[:MAX_STORED_CHARS], json.dumps(meta or {}, default=str), time.time()))
            db.execute("UPDATE conversations SET updated = ? WHERE id = ?", (time.time(), conv_id))

    def set_summary(self, conv_id: str, summary: str, upto: int) -> None:
        with self._db() as db:
            db.execute("UPDATE conversations SET summary = ?, summarized_upto = ? WHERE id = ?", (summary, upto, conv_id))

    def delete(self, conv_id: str, username: str) -> bool:
        if self.get(conv_id, username) is None:
            return False
        with self._db() as db:
            db.execute("DELETE FROM messages WHERE conv_id = ?", (conv_id,))
            db.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
        return True


def user_hash(username: str) -> str:
    return hashlib.sha256(username.encode()).hexdigest()[:10]


def extractive_summary(previous: str, messages: list[dict]) -> str:
    lines = [previous.strip()] if previous.strip() else []
    pending_q = ""
    for m in messages:
        if m["role"] == "user":
            pending_q = " ".join(m["content"].split())[:140]
        else:
            first = " ".join(_SENT.split(" ".join(m["content"].split()))[:1])[:160]
            lines.append(f"- Asked: {pending_q or '(earlier question)'} -> Answer: {first}")
            pending_q = ""
    text = "\n".join(lines)
    return text[-MAX_SUMMARY_CHARS:]


def summarize(llm, previous: str, messages: list[dict]) -> str:
    if getattr(llm, "name", "extractive") == "extractive":
        return extractive_summary(previous, messages)
    turns = "\n".join(f"{m['role']}: {m['content'][:600]}" for m in messages)
    try:
        out = llm.chat([
            {"role": "system", "content": "You maintain the running summary of a conversation between a developer and an assistant that "
                                          "answers questions about ONE software repository. Update the summary with the new turns. Keep: files, "
                                          "functions and classes discussed, conclusions reached, open questions, and what the developer is "
                                          "trying to do. Plain text, at most 150 words. Do not invent anything."},
            {"role": "user", "content": f"Previous summary:\n{previous or '(none)'}\n\nNew turns:\n{turns}\n\nUpdated summary:"}],
            max_tokens=320)
        out = out.strip()
        return out[:MAX_SUMMARY_CHARS] if out else extractive_summary(previous, messages)
    except LLMError:
        return extractive_summary(previous, messages)


@dataclass
class ContextWindow:
    summary: str = ""
    recent: list[dict] = field(default_factory=list)
    folded_messages: int = 0
    total_messages: int = 0


def _clean_turn(m: dict) -> dict:
    text = m["content"]
    if m["role"] == "assistant":
        text, _ = gr.neutralize(text)
    return {"role": m["role"], "content": text, "meta": m.get("meta", {})}


def context_for(store: ConversationStore, conv_id: str, llm, keep_exchanges: int = KEEP_EXCHANGES) -> ContextWindow:
    with _lock(conv_id):
        with store._db() as db:
            row = db.execute("SELECT summary, summarized_upto FROM conversations WHERE id = ?", (conv_id,)).fetchone()
        summary, upto = (row["summary"], row["summarized_upto"]) if row else ("", 0)
        msgs = store.messages(conv_id)
        keep = 2 * keep_exchanges
        boundary = max(0, len(msgs) - keep)
        if boundary > upto:
            summary = summarize(llm, summary, msgs[upto:boundary])
            upto = boundary
            store.set_summary(conv_id, summary, upto)
        summary, _ = gr.neutralize(summary)
        summary, _ = gr.redact_secrets(summary)
        return ContextWindow(summary=summary, recent=[_clean_turn(m) for m in msgs[boundary:]],
                             folded_messages=upto, total_messages=len(msgs))


def refresh_summary(store: ConversationStore, conv_id: str, llm, keep_exchanges: int = KEEP_EXCHANGES) -> None:
    context_for(store, conv_id, llm, keep_exchanges)


def converse(runner, store: ConversationStore, username: str, repo_id: str, question: str,
             conversation_id: Optional[str] = None, top_k: int = 8, llm=None) -> dict:
    llm = llm if llm is not None else runner.llm
    question, secrets_found = gr.redact_secrets(question)
    conv = store.get(conversation_id, username, repo_id) if conversation_id else None
    if conversation_id and conv is None:
        raise KeyError("conversation not found")
    conv_id = conv["id"] if conv else store.create(username, repo_id, " ".join(question.split())[:60])
    window = context_for(store, conv_id, llm)
    resp = runner.chat(question, window.recent, top_k, summary=window.summary,
                       meta={"repo_id": repo_id, "conversation_id": conv_id, "user": user_hash(username)})
    store.append(conv_id, "user", question)
    entities = resp["plan"].get("entities", [])
    store.append(conv_id, "assistant", resp["answer"],
                 {"response": {k: v for k, v in resp.items() if k != "retrieved"}, "entities": entities,
                  "intent": resp["plan"].get("intent")})
    if secrets_found and "secret_in_question" not in resp["guardrails"]["input_flags"]:
        resp["guardrails"]["input_flags"].append("secret_in_question")
    resp["conversation_id"] = conv_id
    resp["memory"] = {"summary_used": bool(window.summary), "recent_messages_sent": len(window.recent),
                      "folded_messages": window.folded_messages, "total_messages_before": window.total_messages}
    return resp
