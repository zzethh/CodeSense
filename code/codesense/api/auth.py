from __future__ import annotations

import logging
import os
import secrets
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Optional

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

log = logging.getLogger("codesense.auth")
_DUMMY_HASH = PasswordHasher().hash("dummy-password-for-timing")


class AuthError(Exception):
    def __init__(self, message: str, status: int = 401):
        super().__init__(message)
        self.status = status


class AuthService:
    def __init__(self, db_path: Path, secret: Optional[str] = None, token_minutes: Optional[int] = None):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.secret = secret or os.environ.get("CODESENSE_JWT_SECRET", "")
        if not self.secret:
            self.secret = secrets.token_urlsafe(48)
            log.warning("CODESENSE_JWT_SECRET is not set: using a random secret; tokens become invalid on restart.")
        elif len(self.secret) < 32:
            raise ValueError("CODESENSE_JWT_SECRET must be at least 32 characters.")
        self.token_seconds = 60 * int(token_minutes or os.environ.get("CODESENSE_TOKEN_MINUTES", "60"))
        self.allow_registration = os.environ.get("CODESENSE_ALLOW_REGISTRATION", "true").lower() != "false"
        self._hasher = PasswordHasher()
        self._fails: dict[str, list[float]] = {}
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS users (username TEXT PRIMARY KEY, pw_hash TEXT NOT NULL, created REAL NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS revoked (jti TEXT PRIMARY KEY, exp REAL NOT NULL)")

    def _db(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=10)

    def register(self, username: str, password: str) -> None:
        if not self.allow_registration:
            raise AuthError("Registration is disabled.", 403)
        try:
            with self._db() as db:
                db.execute("INSERT INTO users VALUES (?, ?, ?)", (username.lower(), self._hasher.hash(password), time.time()))
        except sqlite3.IntegrityError as exc:
            raise AuthError("Username already exists.", 409) from exc

    def authenticate(self, username: str, password: str) -> str:
        key = username.lower()
        now = time.time()
        recent = [t for t in self._fails.get(key, []) if now - t < 300]
        if len(recent) >= 5:
            raise AuthError("Too many failed attempts. Try again in a few minutes.", 429)
        with self._db() as db:
            row = db.execute("SELECT pw_hash FROM users WHERE username = ?", (key,)).fetchone()
        try:
            self._hasher.verify(row[0] if row else _DUMMY_HASH, password)
            ok = row is not None
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            ok = False
        if not ok:
            self._fails[key] = recent + [now]
            raise AuthError("Invalid username or password.", 401)
        self._fails.pop(key, None)
        return key

    def issue_token(self, username: str) -> tuple[str, int]:
        now = int(time.time())
        payload = {"sub": username, "iat": now, "exp": now + self.token_seconds, "jti": uuid.uuid4().hex}
        return jwt.encode(payload, self.secret, algorithm="HS256"), self.token_seconds

    def decode(self, token: str) -> dict:
        try:
            payload = jwt.decode(token, self.secret, algorithms=["HS256"], options={"require": ["exp", "sub", "jti"]})
        except jwt.PyJWTError as exc:
            raise AuthError("Invalid or expired token.") from exc
        with self._db() as db:
            if db.execute("SELECT 1 FROM revoked WHERE jti = ?", (payload["jti"],)).fetchone():
                raise AuthError("Token has been revoked.")
            db.execute("DELETE FROM revoked WHERE exp < ?", (time.time(),))
            exists = db.execute("SELECT 1 FROM users WHERE username = ?", (payload["sub"],)).fetchone()
        if not exists:
            raise AuthError("Unknown user.")
        return payload

    def revoke(self, payload: dict) -> None:
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO revoked VALUES (?, ?)", (payload["jti"], payload["exp"]))
