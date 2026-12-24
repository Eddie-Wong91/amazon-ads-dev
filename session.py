"""Message deduplication and routing to native Codex threads."""

import hashlib
import json
import sqlite3
import tempfile
from pathlib import Path


class Sessions:
    def __init__(self, path):
        self.temp = tempfile.TemporaryDirectory() if path == ":memory:" else None
        self.root = Path(self.temp.name) if self.temp else Path(path).parent / "codex"
        self.db = sqlite3.connect(path)
        # Leave any legacy sessions.history intact, without replaying it.
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS tasks(
                request_id TEXT PRIMARY KEY, chat TEXT, msg TEXT, state TEXT, created_at INTEGER DEFAULT (unixepoch()),
                finished_at INTEGER, UNIQUE(chat,msg));
            CREATE TABLE IF NOT EXISTS events(
                chat TEXT, msg TEXT, status TEXT, created_at INTEGER DEFAULT (unixepoch()),
                PRIMARY KEY(chat, msg));
            CREATE TABLE IF NOT EXISTS threads(
                chat TEXT, sender TEXT, thread_id TEXT NOT NULL, PRIMARY KEY(chat, sender));
        """)

    def close(self):
        self.db.close()
        if self.temp:
            self.temp.cleanup()

    def claim(self, chat, msg):
        with self.db:
            return (
                self.db.execute(
                    "INSERT OR IGNORE INTO events(chat,msg,status) VALUES (?,?,'processing')", (chat, msg)
                ).rowcount
                == 1
            )

    def home(self, chat, sender):
        pair = json.dumps([chat, sender]).encode()
        return self.root / hashlib.sha256(pair).hexdigest()[:32]

    def thread(self, chat, sender):
        row = self.db.execute(
            "SELECT thread_id FROM threads WHERE chat=? AND sender=?", (chat, sender)
        ).fetchone()
        return row[0] if row else None

    def bind(self, chat, sender, thread_id):
        with self.db:
            if thread_id is None:
                self.db.execute("DELETE FROM threads WHERE chat=? AND sender=?", (chat, sender))
            else:
                self.db.execute("INSERT OR REPLACE INTO threads VALUES(?,?,?)", (chat, sender, thread_id))

    def finish(self, chat, msg, status):
        with self.db:
            self.db.execute("UPDATE events SET status=? WHERE chat=? AND msg=?", (status, chat, msg))

    def task(self, chat, msg, request_id, state):
        with self.db:
            self.db.execute(
                """INSERT INTO tasks(request_id,chat,msg,state) VALUES(?,?,?,?)
                ON CONFLICT(request_id) DO UPDATE SET state=excluded.state,
                finished_at=CASE WHEN excluded.state IN ('completed','partial','failed') THEN unixepoch() END""",
                (request_id, chat, msg, state),
            )
