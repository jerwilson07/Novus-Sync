"""Persistent native ticket lifecycle; deliberately not wired to Discord yet."""
import sqlite3
import hashlib
import json
import re
from contextlib import contextmanager
from dataclasses import dataclass

from native_ticket_policy import ticket_topic, validate_answers, panel_channel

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
            db.execute("DROP INDEX IF EXISTS native_ticket_active_v1")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS native_ticket_active_v2
                ON native_tickets_v1(kind,owner_id) WHERE state != 'deleted' AND kind != 'winnings'""")
            db.execute("""CREATE TABLE IF NOT EXISTS native_ticket_competition_v1 (
                competition_id INTEGER PRIMARY KEY, number INTEGER NOT NULL UNIQUE
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS native_ticket_participants_v1 (
                number INTEGER NOT NULL, member_id INTEGER NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('adding','active','removing')),
                PRIMARY KEY(number,member_id)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS native_ticket_staff_reports_v1 (
                number INTEGER PRIMARY KEY
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS native_ticket_report_subjects_v1 (
                number INTEGER NOT NULL, member_id INTEGER NOT NULL,
                PRIMARY KEY(number,member_id)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS native_ticket_reopens_v1 (
                previous_number INTEGER PRIMARY KEY,
                new_number INTEGER UNIQUE NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS native_ticket_archive_hash_v1 (
                number INTEGER PRIMARY KEY, sha256 TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS native_ticket_archive_blob_v1 (
                number INTEGER PRIMARY KEY, archive BLOB NOT NULL
            )""")

            db.execute("""CREATE TABLE IF NOT EXISTS native_ticket_form_v1 (
                number INTEGER PRIMARY KEY, answers TEXT NOT NULL
            )""")

            db.execute("""CREATE TABLE IF NOT EXISTS native_ticket_public_panels_v1 (
                panel TEXT PRIMARY KEY, channel_id INTEGER NOT NULL, message_id INTEGER NOT NULL UNIQUE
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS native_ticket_public_origin_v1 (
                number INTEGER PRIMARY KEY
            )""")

            db.execute("""CREATE TABLE IF NOT EXISTS native_ticket_pilot_panels_v1 (
                channel_id INTEGER NOT NULL, panel TEXT NOT NULL, message_id INTEGER NOT NULL UNIQUE,
                PRIMARY KEY(channel_id,panel)
            )""")

    # Separate public bindings and immutable ticket provenance. Existing pilot
    # rows default to pilot forever, even after the public feature is enabled.
    def public_panels(self):
        with self.transaction() as db:
            return {panel:(channel_id,message_id) for panel,channel_id,message_id in
                    db.execute("SELECT panel,channel_id,message_id FROM native_ticket_public_panels_v1")}

    def save_public_panel(self,panel,channel_id,message_id):
        if channel_id!=panel_channel(panel) or type(message_id) is not int or message_id<=0:
            raise ValueError("Invalid public panel binding")
        with self.transaction() as db:
            db.execute("INSERT INTO native_ticket_public_panels_v1 VALUES (?,?,?)",(panel,channel_id,message_id))

    def is_public_ticket(self,number):
        with self.transaction() as db:
            return db.execute("SELECT 1 FROM native_ticket_public_origin_v1 WHERE number=?",(number,)).fetchone() is not None

    def pilot_panels(self,channel_id):
        with self.transaction() as db:
            return dict(db.execute("SELECT panel,message_id FROM native_ticket_pilot_panels_v1 WHERE channel_id=?",(channel_id,)).fetchall())

    def save_pilot_panel(self,channel_id,panel,message_id):
        with self.transaction() as db:
            db.execute("INSERT INTO native_ticket_pilot_panels_v1 VALUES (?,?,?)",(channel_id,panel,message_id))

    def save_form(self,number,answers):
        with self.transaction() as db:
            row=db.execute("SELECT kind,state FROM native_tickets_v1 WHERE number=?",(number,)).fetchone()
            if not row or row[1]!="creating":
                raise ValueError("Form requires a reserved ticket")
            normalized=validate_answers(row[0],answers)
            db.execute("INSERT INTO native_ticket_form_v1 VALUES (?,?)",(number,json.dumps(normalized)))

    def form_answers(self,number):
        with self.transaction() as db:
            row=db.execute("SELECT answers FROM native_ticket_form_v1 WHERE number=?",(number,)).fetchone()
            return tuple(json.loads(row[0])) if row else None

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

    def open_for_owner(self,owner_id):
        with self.transaction() as db:
            return [TicketRecord(*row) for row in db.execute(
                "SELECT number,kind,owner_id,channel_id,state,transcript_id FROM native_tickets_v1 WHERE owner_id=? AND state='open' AND channel_id IS NOT NULL",(owner_id,)).fetchall()]

    def open_records(self):
        with self.transaction() as db:
            return [TicketRecord(*row) for row in db.execute(
                "SELECT number,kind,owner_id,channel_id,state,transcript_id FROM native_tickets_v1 WHERE state='open' AND channel_id IS NOT NULL ORDER BY number").fetchall()]

    def lifecycle_inventory(self):
        """Read-only counts and exception identifiers; never expose ticket contents."""
        with self.transaction() as db:
            counts=[tuple(row) for row in db.execute("""
                SELECT kind,state,COUNT(*) FROM native_tickets_v1
                GROUP BY kind,state ORDER BY kind,state""")]
            pending=[tuple(row) for row in db.execute("""
                SELECT number,kind,state FROM native_tickets_v1
                WHERE state IN ('creating','archiving','archived')
                ORDER BY number""")]
            participants=[tuple(row) for row in db.execute("""
                SELECT p.number,p.state,COUNT(*) FROM native_ticket_participants_v1 p
                JOIN native_tickets_v1 t ON t.number=p.number
                WHERE p.state!='active' AND t.state!='deleted'
                GROUP BY p.number,p.state ORDER BY p.number,p.state""")]
            missing_hash=[row[0] for row in db.execute("""
                SELECT t.number FROM native_tickets_v1 t
                LEFT JOIN native_ticket_archive_hash_v1 h ON h.number=t.number
                WHERE t.state IN ('archived','deleted') AND h.number IS NULL
                ORDER BY t.number""")]
            return {"counts":counts,"pending":pending,"participants":participants,"missing_hash":missing_hash}

    def by_channel(self, channel_id):
        with self.transaction() as db:
            row = db.execute("SELECT number,kind,owner_id,channel_id,state,transcript_id FROM native_tickets_v1 WHERE channel_id=?", (channel_id,)).fetchone()
            return TicketRecord(*row) if row else None

    def reserve_winnings(self, competition_id, owner_id):
        if type(competition_id) is not int or competition_id <= 0:
            raise ValueError("Invalid competition ID")
        ticket_topic("winnings", owner_id)
        with self.transaction() as db:
            row = db.execute("""SELECT t.number,t.kind,t.owner_id,t.channel_id,t.state,t.transcript_id
                FROM native_tickets_v1 t JOIN native_ticket_competition_v1 c ON c.number=t.number
                WHERE c.competition_id=?""", (competition_id,)).fetchone()
            if row:
                if row[2] != owner_id:
                    raise ValueError("Competition winner mismatch")
                return TicketRecord(*row), False
            cur = db.execute("INSERT INTO native_tickets_v1(kind,owner_id,state) VALUES ('winnings',?,'creating')", (owner_id,))
            number = cur.lastrowid
            db.execute("INSERT INTO native_ticket_competition_v1 VALUES (?,?)", (competition_id,number))
            db.execute("INSERT INTO native_ticket_public_origin_v1 VALUES (?)", (number,))
            return TicketRecord(number,"winnings",owner_id,None,"creating",None), True

    def winnings_competition(self, number):
        with self.transaction() as db:
            row = db.execute("SELECT competition_id FROM native_ticket_competition_v1 WHERE number=?", (number,)).fetchone()
            return row[0] if row else None

    def reserve(self, kind, owner_id, *, public=False, staff_report=False):
        """Return (record, created). Uncertain creates block duplicate attempts."""
        if kind == "winnings":
            raise ValueError("Use competition-specific reservation")
        if staff_report and kind!="report":
            raise ValueError("Only a report can have staff report provenance")
        ticket_topic(kind, owner_id)
        with self.transaction() as db:
            row = db.execute("""SELECT number,kind,owner_id,channel_id,state,transcript_id
                FROM native_tickets_v1 WHERE kind=? AND owner_id=? AND state!='deleted'""",
                (kind,owner_id)).fetchone()
            if row:
                return TicketRecord(*row), False
            cur = db.execute("INSERT INTO native_tickets_v1(kind,owner_id,state) VALUES (?,?,'creating')", (kind,owner_id))
            if public:
                db.execute("INSERT INTO native_ticket_public_origin_v1 VALUES (?)",(cur.lastrowid,))
            if staff_report:
                db.execute("INSERT INTO native_ticket_staff_reports_v1 VALUES (?)",(cur.lastrowid,))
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
                WHERE number=? AND channel_id=? AND state='open'
                AND NOT EXISTS (SELECT 1 FROM native_ticket_participants_v1 WHERE number=? AND state!='active')""", (number,channel_id,number)).rowcount == 1

    def confirm_archive(self, number, channel_id, transcript_id, sha256=None):
        """Only after verifying successful delivery to the private archive."""
        if type(transcript_id) is not int or transcript_id <= 0:
            raise ValueError("Invalid transcript receipt")
        if sha256 is not None and not re.fullmatch(r"[0-9a-f]{64}",sha256):
            raise ValueError("Invalid archive hash")
        with self.transaction() as db:
            changed=db.execute("""UPDATE native_tickets_v1 SET state='archived',transcript_id=?
                WHERE number=? AND channel_id=? AND state='archiving'""",
                (transcript_id,number,channel_id)).rowcount == 1
            if changed and sha256 is not None:
                db.execute("INSERT INTO native_ticket_archive_hash_v1 VALUES (?,?)",(number,sha256))
            return changed

    def archive_hash(self,number):
        with self.transaction() as db:
            row=db.execute("SELECT sha256 FROM native_ticket_archive_hash_v1 WHERE number=?",(number,)).fetchone()
            return row[0] if row else None

    def retain_archive(self,number,receipt_id,data):
        """Persist an immutable, hash-matched copy before removing a Discord attachment."""
        if not isinstance(data,bytes) or not 0<len(data)<=24*1024*1024:
            raise ValueError("Invalid archive bytes")
        digest=hashlib.sha256(data).hexdigest()
        with self.transaction() as db:
            row=db.execute("""SELECT h.sha256 FROM native_tickets_v1 t
                JOIN native_ticket_archive_hash_v1 h ON h.number=t.number
                WHERE t.number=? AND t.transcript_id=? AND t.state='deleted'""",
                (number,receipt_id)).fetchone()
            if not row or row[0]!=digest:
                raise ValueError("Archive identity or digest mismatch")
            existing=db.execute("SELECT archive FROM native_ticket_archive_blob_v1 WHERE number=?",(number,)).fetchone()
            if existing:
                if existing[0]!=data:
                    raise ValueError("Existing archive bytes differ")
            else:
                db.execute("INSERT INTO native_ticket_archive_blob_v1 VALUES (?,?)",(number,data))

    def retained_archive(self,number):
        with self.transaction() as db:
            row=db.execute("""SELECT b.archive,h.sha256 FROM native_ticket_archive_blob_v1 b
                JOIN native_ticket_archive_hash_v1 h ON h.number=b.number
                JOIN native_tickets_v1 t ON t.number=b.number
                WHERE b.number=? AND t.state='deleted'""",(number,)).fetchone()
            if not row or hashlib.sha256(row[0]).hexdigest()!=row[1]:
                return None
            return row[0]

    def deletion_allowed(self, number, channel_id):
        with self.transaction() as db:
            return db.execute("""SELECT 1 FROM native_tickets_v1 WHERE number=? AND channel_id=?
                AND state='archived' AND transcript_id IS NOT NULL
                AND EXISTS (SELECT 1 FROM native_ticket_archive_hash_v1 h WHERE h.number=native_tickets_v1.number)""", (number,channel_id)).fetchone() is not None

    def confirm_deleted(self, number, channel_id):
        """Only after Discord confirms deletion. Never unlock on ambiguous failure."""
        with self.transaction() as db:
            return db.execute("""UPDATE native_tickets_v1 SET state='deleted'
                WHERE number=? AND channel_id=? AND state='archived' AND transcript_id IS NOT NULL
                AND EXISTS (SELECT 1 FROM native_ticket_archive_hash_v1 h WHERE h.number=native_tickets_v1.number)""",
                (number,channel_id)).rowcount == 1


    def participants(self, number):
        """Return durable participant states, including uncertain operations."""
        with self.transaction() as db:
            return dict(db.execute("SELECT member_id,state FROM native_ticket_participants_v1 WHERE number=?", (number,)))

    def begin_participant(self, number, channel_id, member_id, add):
        if type(member_id) is not int or member_id <= 0:
            raise ValueError("Invalid participant")
        with self.transaction() as db:
            row=db.execute("SELECT owner_id,state FROM native_tickets_v1 WHERE number=? AND channel_id=?", (number,channel_id)).fetchone()
            if not row or row[1]!="open" or row[0]==member_id:
                return False
            if db.execute("SELECT 1 FROM native_ticket_participants_v1 WHERE number=? AND state!='active'",(number,)).fetchone():
                return False
            if add:
                return db.execute("INSERT OR IGNORE INTO native_ticket_participants_v1 VALUES (?,?,'adding')",(number,member_id)).rowcount==1
            return db.execute("UPDATE native_ticket_participants_v1 SET state='removing' WHERE number=? AND member_id=? AND state='active'",(number,member_id)).rowcount==1

    def confirm_participant(self, number, channel_id, member_id, add):
        """Call only after fetching the channel and verifying actual permissions."""
        with self.transaction() as db:
            if not db.execute("SELECT 1 FROM native_tickets_v1 WHERE number=? AND channel_id=? AND state='open'",(number,channel_id)).fetchone():
                return False
            if add:
                changed=db.execute("UPDATE native_ticket_participants_v1 SET state='active' WHERE number=? AND member_id=? AND state='adding'",(number,member_id)).rowcount==1
                # Only staff can add participants to reports. Record subjects
                # atomically with the verified access receipt on a staff-owned
                # report; never infer subjects from conversation participants.
                if changed and db.execute("SELECT 1 FROM native_ticket_staff_reports_v1 WHERE number=?",(number,)).fetchone():
                    db.execute("INSERT OR IGNORE INTO native_ticket_report_subjects_v1 VALUES (?,?)",(number,member_id))
                return changed
            return db.execute("DELETE FROM native_ticket_participants_v1 WHERE number=? AND member_id=? AND state='removing'",(number,member_id)).rowcount==1

    def is_staff_report(self, number):
        with self.transaction() as db:
            return db.execute("SELECT 1 FROM native_ticket_staff_reports_v1 WHERE number=?",(number,)).fetchone() is not None

    def report_conduct_routes(self, number=None):
        """Only fully archived/deleted reports with an explicit subject."""
        with self.transaction() as db:
            return db.execute("""SELECT s.number,s.member_id FROM native_ticket_report_subjects_v1 s
                JOIN native_tickets_v1 t ON t.number=s.number
                JOIN native_ticket_archive_hash_v1 h ON h.number=t.number
                WHERE t.kind='report' AND t.state='deleted' AND t.transcript_id IS NOT NULL
                AND (? IS NULL OR s.number=?) ORDER BY s.number,s.member_id""",(number,number)).fetchall()

    def backfill_report_subject(self, number, member_id):
        """Operator-approved historic association; require original explicit invite."""
        with self.transaction() as db:
            verified=db.execute("""SELECT 1 FROM native_tickets_v1 t
                JOIN native_ticket_participants_v1 p ON p.number=t.number
                JOIN native_ticket_archive_hash_v1 h ON h.number=t.number
                WHERE t.number=? AND t.kind='report' AND t.state='deleted'
                AND t.transcript_id IS NOT NULL AND p.member_id=? AND p.state='active'
                AND t.owner_id!=p.member_id""",(number,member_id)).fetchone()
            if not verified:
                raise ValueError("Historical report subject invite or archive not verified")
            db.execute("INSERT OR IGNORE INTO native_ticket_report_subjects_v1 VALUES (?,?)",(number,member_id))


    def by_transcript(self, transcript_id):
        with self.transaction() as db:
            row=db.execute("SELECT number,kind,owner_id,channel_id,state,transcript_id FROM native_tickets_v1 WHERE transcript_id=?",(transcript_id,)).fetchone()
            return TicketRecord(*row) if row else None

    def reserve_reopen(self, previous_number, transcript_id, *, staff_report=False):
        """Create a linked successor exactly once, only for a confirmed deletion.
        The archived row and attachment receipt are never overwritten.
        """
        with self.transaction() as db:
            row=db.execute("SELECT number,kind,owner_id,channel_id,state,transcript_id FROM native_tickets_v1 WHERE number=? AND transcript_id=? AND state='deleted'",(previous_number,transcript_id)).fetchone()
            if not row:
                raise ValueError("Original ticket is not confirmed deleted")
            original=TicketRecord(*row)
            linked=db.execute("SELECT new_number FROM native_ticket_reopens_v1 WHERE previous_number=?",(previous_number,)).fetchone()
            if linked:
                existing=db.execute("SELECT number,kind,owner_id,channel_id,state,transcript_id FROM native_tickets_v1 WHERE number=?",(linked[0],)).fetchone()
                return TicketRecord(*existing),False
            active=db.execute("SELECT 1 FROM native_tickets_v1 WHERE kind=? AND owner_id=? AND state!='deleted'",(original.kind,original.owner_id)).fetchone()
            if active:
                raise ValueError("An active ticket already exists")
            cur=db.execute("INSERT INTO native_tickets_v1(kind,owner_id,state) VALUES (?,?,'creating')",(original.kind,original.owner_id))
            if db.execute("SELECT 1 FROM native_ticket_public_origin_v1 WHERE number=?",(previous_number,)).fetchone():
                db.execute("INSERT INTO native_ticket_public_origin_v1 VALUES (?)",(cur.lastrowid,))
            if staff_report and original.kind=="report":
                db.execute("INSERT INTO native_ticket_staff_reports_v1 VALUES (?)",(cur.lastrowid,))
            db.execute("INSERT INTO native_ticket_reopens_v1 VALUES (?,?)",(previous_number,cur.lastrowid))
            return TicketRecord(cur.lastrowid,original.kind,original.owner_id,None,"creating",None),True

