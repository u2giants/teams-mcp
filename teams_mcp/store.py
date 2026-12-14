"""SQLite ask log: who asked what, and where each reply went."""

from __future__ import annotations

import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

from .routing import Ask

_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
EXPIRE_AFTER = timedelta(days=7)

SCHEMA = """
CREATE TABLE IF NOT EXISTS asks (
  ref TEXT PRIMARY KEY, asker TEXT NOT NULL, chat_id TEXT NOT NULL,
  message_id TEXT NOT NULL, recipient_id TEXT NOT NULL, recipient_name TEXT,
  text TEXT NOT NULL, created TEXT NOT NULL, status TEXT NOT NULL,
  wait_key TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
  message_id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, sender_id TEXT,
  sender_name TEXT, created TEXT NOT NULL, text TEXT, route TEXT NOT NULL,
  ref TEXT, candidates TEXT
);
CREATE INDEX IF NOT EXISTS messages_ref ON messages(ref);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class Store:
    def __init__(self, path: str):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)

    def new_ref(self) -> str:
        while True:
            ref = "Q-" + "".join(secrets.choice(_ALPHABET) for _ in range(4))
            if self.get_ask(ref) is None:
                return ref

    def add_ask(self, ref, asker, chat_id, message_id, recipient_id, recipient_name, text, created) -> str:
        key = secrets.token_urlsafe(24)
        with self._lock:
            self._db.execute(
                "INSERT INTO asks VALUES (?,?,?,?,?,?,?,?,?,?)",
                (ref, asker, chat_id, message_id, recipient_id, recipient_name, text, created, "open", key),
            )
            self._db.commit()
        return key

    def get_ask(self, ref: str):
        with self._lock:
            return self._db.execute("SELECT * FROM asks WHERE ref=?", (ref,)).fetchone()

    def asks_for_chat(self, chat_id: str) -> list[Ask]:
        with self._lock:
            rows = self._db.execute(
                "SELECT ref, chat_id, message_id, recipient_id, created, status FROM asks WHERE chat_id=?",
                (chat_id,),
            ).fetchall()
        return [Ask(**dict(r)) for r in rows]

    def open_chat_ids(self) -> list[str]:
        with self._lock:
            return [r[0] for r in self._db.execute("SELECT DISTINCT chat_id FROM asks WHERE status='open'")]

    def expire_old(self, now: datetime | None = None) -> int:
        cutoff = ((now or datetime.now(timezone.utc)) - EXPIRE_AFTER).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        with self._lock:
            cur = self._db.execute("UPDATE asks SET status='expired' WHERE status='open' AND created < ?", (cutoff,))
            self._db.commit()
            return cur.rowcount

    def close_ask(self, ref: str) -> str | None:
        """Close an open ask. Returns the resulting status, or None if the ref is unknown."""
        with self._lock:
            self._db.execute("UPDATE asks SET status='closed' WHERE ref=? AND status='open'", (ref,))
            self._db.commit()
            row = self._db.execute("SELECT status FROM asks WHERE ref=?", (ref,)).fetchone()
        return row[0] if row else None

    def seen(self, message_id: str) -> bool:
        with self._lock:
            return self._db.execute("SELECT 1 FROM messages WHERE message_id=?", (message_id,)).fetchone() is not None

    def record_message(self, msg, sender_name, route) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR IGNORE INTO messages VALUES (?,?,?,?,?,?,?,?,?)",
                (msg.message_id, msg.chat_id, msg.sender_id, sender_name, msg.created, msg.text,
                 route.kind, route.ref, ",".join(route.candidates)),
            )
            if route.ref and route.kind in ("quoted", "tag", "single"):
                self._db.execute("UPDATE asks SET status='answered' WHERE ref=? AND status='open'", (route.ref,))
            self._db.commit()

    def replies(self, ref: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT message_id, sender_name, created, text, route FROM messages WHERE ref=? ORDER BY created",
                (ref,),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_asks(self, asker: str | None = None, limit: int = 50) -> list[dict]:
        q = "SELECT ref, asker, recipient_name, text, created, status FROM asks"
        args: tuple = ()
        if asker:
            q += " WHERE asker=?"
            args = (asker,)
        q += " ORDER BY created DESC LIMIT ?"
        with self._lock:
            return [dict(r) for r in self._db.execute(q, (*args, limit)).fetchall()]
