"""Durable turn state. Conditional updates resolve competing terminal events."""

import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path


class Store:
    def __init__(self, directory):
        root = Path(directory)
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = root / "turns.sqlite3"
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        with self.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS turns (
                id TEXT PRIMARY KEY, bot TEXT, kind TEXT, status TEXT,
                created_at REAL, answered_at REAL, messages TEXT, message TEXT,
                reply TEXT, history TEXT, meta TEXT, delivery TEXT)""")

            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS late_delivered (turn_id TEXT PRIMARY KEY)"
            )
            if "late_delivered" in {
                r[1] for r in db.execute("PRAGMA table_info(turns)")
            }:
                db.execute(
                    "INSERT OR IGNORE INTO late_delivered SELECT id FROM turns WHERE late_delivered=1"
                )
                db.execute("DROP INDEX IF EXISTS late_replies")
                db.execute("ALTER TABLE turns DROP COLUMN late_delivered")
            db.execute("""CREATE INDEX IF NOT EXISTS late_replies ON turns(bot,kind,answered_at)
                          WHERE status IN ('timeout','error')""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS forget_late AFTER DELETE ON turns
                          BEGIN DELETE FROM late_delivered WHERE turn_id=OLD.id; END""")

    def late_answers(self, bot, kind, group, current):
        room = (group or {}).get("room")
        if kind == "group" and room is None:
            return []
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                """SELECT id,reply,meta FROM turns WHERE bot=? AND kind=?
                AND status IN ('timeout','error') AND answered_at>=? AND NOT EXISTS (SELECT 1 FROM late_delivered WHERE turn_id=turns.id)
                AND reply!='(pass)' AND answered_at <= (SELECT created_at FROM turns WHERE id=?)
                ORDER BY answered_at""",
                (bot, kind, time.time() - 86400, current),
            )
            matches = [
                row
                for row in rows
                if kind == "direct"
                or (json.loads(row["meta"]) or {}).get("room") == room
            ]
            db.executemany(
                "INSERT INTO late_delivered(turn_id) VALUES (?)",
                [(r["id"],) for r in matches],
            )
            return [r["reply"] for r in matches]

    def purge(self, days, dry_run=False):
        with self.db() as db:
            where = " FROM turns WHERE status!='pending' AND coalesce(answered_at,created_at)<?"
            cutoff = (time.time() - days * 86400,)
            if dry_run:
                return db.execute("SELECT count(*)" + where, cutoff).fetchone()[0]
            return db.execute("DELETE" + where, cutoff).rowcount

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, bot, kind, messages, message, history, group, status):
        key = "turn_" + secrets.token_urlsafe(24)
        with self.db() as db:
            db.execute(
                "INSERT INTO turns (id,bot,kind,status,created_at,answered_at,messages,message,reply,history,meta,delivery) VALUES (?,?,?,?,?,NULL,?,?,NULL,?,?,NULL)",
                (
                    key,
                    bot,
                    kind,
                    status,
                    time.time(),
                    json.dumps(messages),
                    message,
                    json.dumps(history),
                    json.dumps(group),
                ),
            )
        return key

    def owner(self, key):
        with self.db() as db:
            row = db.execute("SELECT bot FROM turns WHERE id=?", (key,)).fetchone()
            return row[0] if row else None

    def get(self, key):
        with self.db() as db:
            row = db.execute("SELECT * FROM turns WHERE id=?", (key,)).fetchone()
        if row:
            turn = dict(row)
            turn["group"] = json.loads(turn.pop("meta"))
            for k in ("messages", "history"):
                turn[k] = json.loads(turn[k])
            return turn

    def counts(self):
        with self.db() as db:
            return dict(db.execute("SELECT status,count(*) FROM turns GROUP BY status"))

    def recent(self, limit, bot, status):
        with self.db() as db:
            return [
                dict(row)
                for row in db.execute(
                    """
                SELECT id,bot,kind,status,created_at,answered_at,delivery FROM turns
                WHERE (? IS NULL OR bot=?) AND (? IS NULL OR status=?)
                ORDER BY created_at DESC LIMIT ?""",
                    (bot, bot, status, status, limit),
                )
            ]

    def expire_pending(self):
        with self.db() as db:
            db.execute("UPDATE turns SET status='timeout' WHERE status='pending'")

    def expire(self, key):
        with self.db() as db:
            db.execute(
                "UPDATE turns SET status='timeout' WHERE id=? AND status='pending'",
                (key,),
            )

    def delivered(self, key, result, ok):
        with self.db() as db:
            db.execute(
                """UPDATE turns SET delivery=?, status=CASE
                WHEN status='pending' AND NOT ? THEN 'error' ELSE status END WHERE id=?""",
                (result, ok, key),
            )

    def reply(self, key, text):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT status,reply,kind FROM turns WHERE id=?", (key,)
            ).fetchone()
            if not row:
                return 404
            answer = text.strip() or ("(pass)" if row["kind"] == "group" else "…")
            status = row["status"]
            if status == "answered" and row["reply"] == answer:
                return 200
            if status in ("pending", "timeout", "error") and row["reply"] is None:
                db.execute(
                    "UPDATE turns SET reply=?,answered_at=?,status=? WHERE id=?",
                    (
                        answer,
                        time.time(),
                        "answered" if status == "pending" else status,
                        key,
                    ),
                )
            return 200 if status == "pending" else 409
