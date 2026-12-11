"""Persistent native ticket lifecycle; deliberately not wired to Discord yet."""
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass

from native_ticket_policy import ticket_topic

@dataclass(frozen=True)
class TicketRecord:
    number: int
    kind: str
    owner_id: int
    channel_id: int | None
    state: str
    transcript_id: int | None

class TicketStore:
    def __init__(self, path):
        self.path = str(path)
        with self.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS native_tickets_v1 (
                number INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                owner_id INTEGER NOT NULL,
                channel_id INTEGER UNIQUE,
                state TEXT NOT NULL CHECK(state IN ('creating','open','archiving','archived','deleted')),
                transcript_id INTEGER UNIQUE
            )""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS native_ticket_active_v1
                ON native_tickets_v1(kind,owner_id) WHERE state != 'deleted'""")

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=15)
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def get(self, number):
        with self.transaction() as db:
            row = db.execute("SELECT number,kind,owner_id,channel_id,state,transcript_id FROM native_tickets_v1 WHERE number=?", (number,)).fetchone()
            return TicketRecord(*row) if row else None

    def by_channel(self, channel_id):
        with self.transaction() as db:
            row = db.execute("SELECT number,kind,owner_id,channel_id,state,transcript_id FROM native_tickets_v1 WHERE channel_id=?", (channel_id,)).fetchone()
            return TicketRecord(*row) if row else None

    def reserve(self, kind, owner_id):
        """Return (record, created). Uncertain creates block duplicate attempts."""
        ticket_topic(kind, owner_id)
        with self.transaction() as db:
            row = db.execute("""SELECT number,kind,owner_id,channel_id,state,transcript_id
                FROM native_tickets_v1 WHERE kind=? AND owner_id=? AND state!='deleted'""",
                (kind,owner_id)).fetchone()
            if row:
                return TicketRecord(*row), False
            cur = db.execute("INSERT INTO native_tickets_v1(kind,owner_id,state) VALUES (?,?,'creating')", (kind,owner_id))
            return TicketRecord(cur.lastrowid,kind,owner_id,None,"creating",None), True

    def opened(self, number, channel_id):
        """Only after fetching the channel and verifying privacy and identity."""
        if type(channel_id) is not int or channel_id <= 0:
            raise ValueError("Invalid channel")
        with self.transaction() as db:
            return db.execute("""UPDATE native_tickets_v1 SET channel_id=?,state='open'
                WHERE number=? AND state='creating' AND channel_id IS NULL""", (channel_id,number)).rowcount == 1

    def begin_archive(self, number, channel_id):
        with self.transaction() as db:
            return db.execute("""UPDATE native_tickets_v1 SET state='archiving'
                WHERE number=? AND channel_id=? AND state='open'""", (number,channel_id)).rowcount == 1

    def confirm_archive(self, number, channel_id, transcript_id):
        """Only after verifying successful delivery to the private archive."""
        if type(transcript_id) is not int or transcript_id <= 0:
            raise ValueError("Invalid transcript receipt")
        with self.transaction() as db:
            return db.execute("""UPDATE native_tickets_v1 SET state='archived',transcript_id=?
                WHERE number=? AND channel_id=? AND state='archiving'""",
                (transcript_id,number,channel_id)).rowcount == 1

    def deletion_allowed(self, number, channel_id):
        with self.transaction() as db:
            return db.execute("""SELECT 1 FROM native_tickets_v1 WHERE number=? AND channel_id=?
                AND state='archived' AND transcript_id IS NOT NULL""", (number,channel_id)).fetchone() is not None

    def confirm_deleted(self, number, channel_id):
        """Only after Discord confirms deletion. Never unlock on ambiguous failure."""
        with self.transaction() as db:
            return db.execute("""UPDATE native_tickets_v1 SET state='deleted'
                WHERE number=? AND channel_id=? AND state='archived' AND transcript_id IS NOT NULL""",
                (number,channel_id)).rowcount == 1
