"""SQLite access."""
import sqlite3


class Database:
    """Thin wrapper around a sqlite3 connection."""

    def __init__(self, path: str = "shop.db"):
        self.conn = sqlite3.connect(path)

    def execute(self, sql: str, params: tuple = ()):
        return self.conn.execute(sql, params)
