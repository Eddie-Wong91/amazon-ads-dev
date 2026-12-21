"""Persistent deduplication and bounded conversation context."""
import json
import sqlite3


class Sessions:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS events(
                chat TEXT, msg TEXT, status TEXT, created_at INTEGER DEFAULT (unixepoch()),
                PRIMARY KEY(chat, msg));
            CREATE TABLE IF NOT EXISTS sessions(
                chat TEXT, sender TEXT, history TEXT, PRIMARY KEY(chat, sender));
        """)

    def claim(self, chat, msg):
        with self.db:
            return self.db.execute("INSERT OR IGNORE INTO events(chat,msg,status) "
                                   "VALUES (?,?,'processing')", (chat, msg)).rowcount == 1

    def history(self, chat, sender):
        row = self.db.execute("SELECT history FROM sessions WHERE chat=? AND sender=?",
                              (chat, sender)).fetchone()
        return json.loads(row[0]) if row else []

    def finish(self, chat, msg, status, sender, history=None):
        with self.db:
            self.db.execute("UPDATE events SET status=? WHERE chat=? AND msg=?",
                            (status, chat, msg))
            if history is not None:
                self.db.execute("INSERT OR REPLACE INTO sessions VALUES(?,?,?)",
                                (chat, sender, json.dumps(history[-6:], ensure_ascii=False)))
