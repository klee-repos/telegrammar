"""The chat's memory: what the owner and the bot said in the last day, the owner's lasting
notes, and a small key-value store (the Telegram offset).

One SQLite file in the app's state directory (`chat.db`). Every process of the app that sends
Telegram text should record it here through a `Recorder`, so the chat agent knows what the
owner has seen, also an alert from another process.

A text is recorded BEFORE it is sent (status 'sending'), then marked 'sent' or 'failed'. A
writer that cannot write touches `chat.gap` and still sends: a reader that needs a complete
record can then fall back to the owner's own words of this turn (`gap_ms`).

Each thread uses its own connection; every write is one statement.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from . import trace

FILE = "chat.db"
GAP_FILE = "chat.gap"
MESSAGES_KEEP_MS = 24 * 3_600_000
MEMORIES_MAX = 50
BUSY_MS = 2000
OWNER = "owner"

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, time_ms INTEGER,
  who TEXT, source TEXT, status TEXT, text TEXT, chat_id TEXT, tg_id INTEGER, done_ms INTEGER);
CREATE INDEX IF NOT EXISTS messages_time ON messages(time_ms);
CREATE TABLE IF NOT EXISTS memories(id INTEGER PRIMARY KEY AUTOINCREMENT, time_ms INTEGER,
  text TEXT);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS intake(id INTEGER PRIMARY KEY AUTOINCREMENT, time_ms INTEGER,
  chat_id TEXT, tg_id INTEGER, text TEXT, reply_to_id INTEGER, reply_text TEXT,
  date_s REAL, status TEXT, UNIQUE(chat_id, tg_id));
"""
# intake row states (Config.intake="at_least_once"): received -> dispatched (on_message
# runs) -> queued (not consumed: a turn input) or answered (consumed, or its turn ended).
INTAKE_STATES = ("received", "dispatched", "queued", "answered")


def now_ms() -> int:
    return int(time.time() * 1000)


class Memory:
    def __init__(self, state_dir: str | Path, bot_name: str = "bot",
                 keep_ms: int = MESSAGES_KEEP_MS, memories_max: int = MEMORIES_MAX) -> None:
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / FILE
        self.gap = self.dir / GAP_FILE
        self.bot_name = bot_name
        self.keep_ms = keep_ms
        self.memories_max = memories_max
        self._local = threading.local()
        self._gap_said = False

    # ------------------------------------------------------------------ connection
    def _db(self) -> sqlite3.Connection:
        db = getattr(self._local, "db", None)
        if db is None:
            db = sqlite3.connect(self.path, timeout=BUSY_MS / 1000, isolation_level=None)
            db.row_factory = sqlite3.Row
            db.execute(f"PRAGMA busy_timeout={BUSY_MS}")
            # Two processes that open a new file at once can meet on the switch to WAL, which
            # does not wait on the busy timeout: try the setup again for a moment.
            for attempt in range(40):
                try:
                    if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                        db.execute("PRAGMA journal_mode=WAL")
                    db.executescript(SCHEMA)
                    break
                except sqlite3.OperationalError:
                    if attempt == 39:
                        db.close()
                        raise
                    time.sleep(0.05)
            self._local.db = db
        return db

    def close(self) -> None:
        db = getattr(self._local, "db", None)
        if db is not None:
            db.close()
            self._local.db = None

    def mark_gap(self, error: Exception) -> None:
        """A sent text that may have no row: readers that need every row fall back."""
        try:
            self.gap.touch()
            os.utime(self.gap, None)
        except OSError:
            pass
        if not self._gap_said:
            self._gap_said = True
            trace.emit("chat.memory_gap", severity="WARNING", path=str(self.path),
                       error=f"{type(error).__name__}: {error}")

    def gap_ms(self) -> int | None:
        try:
            return int(self.gap.stat().st_mtime * 1000)
        except OSError:
            return None

    # ------------------------------------------------------------------ writes
    def begin(self, source: str, text: str, chat_id: str | None = None) -> int | None:
        """A bot text that is about to go out. Returns its row id, or None (gap marked)."""
        try:
            cur = self._db().execute(
                "INSERT INTO messages(time_ms, who, source, status, text, chat_id) "
                "VALUES(?, ?, ?, 'sending', ?, ?)", (now_ms(), self.bot_name, source, text,
                                                      chat_id))
            return int(cur.lastrowid or 0)
        except (sqlite3.Error, OSError) as exc:
            self.mark_gap(exc)
            return None

    def done(self, rid: int | None, ok: bool, tg_id: int | None = None) -> None:
        if rid is None:
            return
        try:
            self._db().execute("UPDATE messages SET status=?, tg_id=?, done_ms=? WHERE id=?",
                               ("sent" if ok else "failed", tg_id, now_ms(), rid))
        except (sqlite3.Error, OSError) as exc:
            self.mark_gap(exc)

    def owner(self, text: str, tg_id: int | None = None, chat_id: str | None = None,
              source: str = "chat") -> int | None:
        """A text from the owner. Only the chat process calls it. `source` "stale": a text
        that waited while the chat was away and did not run."""
        try:
            cur = self._db().execute(
                "INSERT INTO messages(time_ms, who, source, status, text, chat_id, tg_id, "
                "done_ms) VALUES(?, ?, ?, 'sent', ?, ?, ?, ?)",
                (now_ms(), OWNER, source, text, chat_id, tg_id, now_ms()))
            return int(cur.lastrowid or 0)
        except (sqlite3.Error, OSError) as exc:
            self.mark_gap(exc)
            return None

    def prune(self) -> None:
        try:
            self._db().execute("DELETE FROM messages WHERE time_ms < ?",
                               (now_ms() - self.keep_ms,))
        except (sqlite3.Error, OSError) as exc:
            trace.emit("chat.memory_prune_failed", severity="WARNING",
                       error=f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------ reads
    def recent(self, since_ms: int, limit: int = 40) -> list[dict[str, Any]]:
        """The newest `limit` messages since `since_ms`, oldest first. Raises sqlite3.Error."""
        rows = self._db().execute(
            "SELECT * FROM messages WHERE time_ms >= ? ORDER BY id DESC LIMIT ?",
            (since_ms, limit)).fetchall()
        return [dict(r) for r in reversed(rows)]

    def after(self, rid: int) -> list[dict[str, Any]]:
        """Every message written after row `rid`, oldest first. Raises sqlite3.Error."""
        return [dict(r) for r in self._db().execute(
            "SELECT * FROM messages WHERE id > ? ORDER BY id", (rid,))]

    # ------------------------------------------------------------------ memories
    def remember(self, text: str) -> int:
        db = self._db()
        cur = db.execute("INSERT INTO memories(time_ms, text) VALUES(?, ?)", (now_ms(), text))
        db.execute("DELETE FROM memories WHERE id NOT IN (SELECT id FROM memories ORDER BY id "
                   "DESC LIMIT ?)", (self.memories_max,))
        return int(cur.lastrowid or 0)

    def forget(self, mid: int) -> bool:
        return self._db().execute("DELETE FROM memories WHERE id=?", (int(mid),)).rowcount > 0

    def memories(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._db().execute("SELECT * FROM memories ORDER BY id")]

    # ------------------------------------------------------------------ intake
    def intake_add(self, chat_id: str, tg_id: int, text: str, reply_to_id: int | None,
                   reply_text: str | None, date_s: float | None) -> int | None:
        """A new owner text, before the offset moves. None: this update came before (the
        unique index drops it)."""
        cur = self._db().execute(
            "INSERT OR IGNORE INTO intake(time_ms, chat_id, tg_id, text, reply_to_id, "
            "reply_text, date_s, status) VALUES(?, ?, ?, ?, ?, ?, ?, 'received')",
            (now_ms(), str(chat_id), int(tg_id), text, reply_to_id, reply_text, date_s))
        return int(cur.lastrowid) if cur.rowcount else None

    def intake_set(self, ids: list[int], status: str) -> None:
        assert status in INTAKE_STATES
        if ids:
            self._db().executemany("UPDATE intake SET status=? WHERE id=?",
                                   [(status, int(i)) for i in ids])

    def intake_rows(self, status: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self._db().execute(
            "SELECT * FROM intake WHERE status=? ORDER BY id", (status,))]

    def intake_seen(self, chat_id: str, tg_id: int) -> bool:
        return self._db().execute("SELECT 1 FROM intake WHERE chat_id=? AND tg_id=?",
                                  (str(chat_id), int(tg_id))).fetchone() is not None

    def intake_prune(self) -> None:
        self._db().execute("DELETE FROM intake WHERE status='answered' AND time_ms < ?",
                           (now_ms() - 7 * 86_400_000,))

    # ------------------------------------------------------------------ key-value
    def kv_get(self, key: str) -> str | None:
        row = self._db().execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return None if row is None else row[0]

    def kv_set(self, key: str, value: Any) -> None:
        self._db().execute("INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE "
                           "SET value=excluded.value", (key, None if value is None else str(value)))


class Recorder:
    """What a sender in another process holds: write the row, send, mark it. Never raises.

        rec = Recorder(Memory(state_dir, "mybot"), source="alerts")
        rid = rec.begin(text); ok = send(text); rec.done(rid, ok, message_id)
    """

    def __init__(self, memory: Memory, source: str) -> None:
        self.memory = memory
        self.source = source

    def begin(self, text: str) -> int | None:
        try:
            return self.memory.begin(self.source, text)
        except Exception as exc:  # noqa: BLE001 - a record must never cost a send
            self.memory.mark_gap(exc)
            return None

    def done(self, rid: int | None, ok: bool, tg_id: int | None = None) -> None:
        try:
            self.memory.done(rid, ok, tg_id)
        except Exception as exc:  # noqa: BLE001
            self.memory.mark_gap(exc)
