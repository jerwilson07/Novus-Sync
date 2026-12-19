"""Persistent per-episode deadline overrides and lifecycle delivery ledger."""
import datetime as dt
import sqlite3
from contextlib import closing

DB = "wom_multi.db"

def db():
    conn = sqlite3.connect(DB, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn

def init():
    with closing(db()) as c, c:
        c.execute("""CREATE TABLE IF NOT EXISTS trial_deadline_extensions (
            episode_id INTEGER PRIMARY KEY, base_deadline TEXT NOT NULL,
            deadline TEXT NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS trial_lifecycle_events (
            episode_id INTEGER NOT NULL, deadline TEXT NOT NULL, member_id INTEGER NOT NULL,
            pathway TEXT NOT NULL, reminder TEXT, expired_dm TEXT, staff_message INTEGER,
            followup INTEGER, eligible INTEGER, decision TEXT, actor INTEGER,
            decided_at TEXT, new_deadline TEXT, decision_dm TEXT, staff_final INTEGER,
            PRIMARY KEY (episode_id,deadline))""")
        if "conclusion_reason" not in {row[1] for row in c.execute("PRAGMA table_info(trial_lifecycle_events)")}:
            c.execute("ALTER TABLE trial_lifecycle_events ADD COLUMN conclusion_reason TEXT")
        c.execute("""CREATE TABLE IF NOT EXISTS trial_report_refresh (
            id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL, pending INTEGER NOT NULL)""")
        c.execute("INSERT OR IGNORE INTO trial_report_refresh VALUES (1,0,0)")
        c.execute("""CREATE TABLE IF NOT EXISTS trial_conclusion_notices (
            staff_message INTEGER PRIMARY KEY, notice_message INTEGER NOT NULL)""")

def stamp(value):
    return value.astimezone(dt.timezone.utc).isoformat()

def parse(value):
    return dt.datetime.fromisoformat(value)

def effective_deadline(episode_id, base):
    if base is None:
        return None
    with closing(db()) as c:
        row = c.execute("SELECT deadline FROM trial_deadline_extensions WHERE episode_id=? AND base_deadline=?",
                        (episode_id, stamp(base))).fetchone()
    return parse(row[0]) if row else base

def extension_deadline(deadline, now, days):
    if days not in (3,7):
        raise ValueError("Only 3 or 7 days may be added.")
    return max(deadline,now) + dt.timedelta(days=days)

def event(episode_id, deadline):
    with closing(db()) as c:
        return c.execute("SELECT * FROM trial_lifecycle_events WHERE episode_id=? AND deadline=?",
                         (episode_id,stamp(deadline))).fetchone()

def ensure_event(episode_id, member_id, pathway, deadline):
    with closing(db()) as c,c:
        c.execute("INSERT OR IGNORE INTO trial_lifecycle_events(episode_id,deadline,member_id,pathway) VALUES (?,?,?,?)",
                  (episode_id,stamp(deadline),member_id,pathway))
    return event(episode_id, deadline)

def patch(row, **values):
    allowed = {"reminder","expired_dm","staff_message","followup","eligible","decision","actor",
               "decided_at","new_deadline","decision_dm","staff_final","conclusion_reason"}
    if not values or not set(values) <= allowed:
        raise ValueError("Invalid lifecycle update")
    with closing(db()) as c,c:
        c.execute("UPDATE trial_lifecycle_events SET "+",".join(k+"=?" for k in values)+
                  " WHERE episode_id=? AND deadline=?",
                  (*values.values(),row["episode_id"],row["deadline"]))

def by_message(message_id):
    with closing(db()) as c:
        return c.execute("SELECT * FROM trial_lifecycle_events WHERE staff_message=?",(message_id,)).fetchone()

def unfinished():
    with closing(db()) as c:
        return c.execute("""SELECT * FROM trial_lifecycle_events
            WHERE decision IS NULL OR decision_dm IS NULL OR staff_final IS NULL""").fetchall()

def extend(row, base, now, days, actor):
    if (base is None or type(actor) is not int or actor<=0 or
            now.tzinfo is None or base.tzinfo is None):
        raise ValueError("Current staff and verified trial deadline required.")
    previous = parse(row["deadline"])
    if previous>now:
        raise ValueError("The trial deadline has not expired.")
    deadline = extension_deadline(previous, now, days)
    with closing(db()) as c,c:
        # Serialize the deadline check and update even if another staff
        # request arrived through a different review card/process.
        c.execute("BEGIN IMMEDIATE")
        saved = c.execute("SELECT base_deadline,deadline FROM trial_deadline_extensions WHERE episode_id=?",
                          (row["episode_id"],)).fetchone()
        effective = saved["deadline"] if saved and saved["base_deadline"]==stamp(base) else stamp(base)
        if row["deadline"]!=effective:
            raise ValueError("The trial deadline changed. Use the current review.")
        changed = c.execute("""UPDATE trial_lifecycle_events SET decision='extended',actor=?,decided_at=?,new_deadline=?
            WHERE episode_id=? AND deadline=? AND decision IS NULL""",
            (actor,stamp(now),stamp(deadline),row["episode_id"],row["deadline"])).rowcount
        if changed != 1:
            raise ValueError("This review is already resolved.")
        c.execute("INSERT OR REPLACE INTO trial_deadline_extensions VALUES (?,?,?)",
                  (row["episode_id"],stamp(base),stamp(deadline)))
        c.execute("UPDATE trial_report_refresh SET pending=1,version=version+1 WHERE id=1")
    return deadline

def mark_dirty():
    with closing(db()) as c,c:
        c.execute("UPDATE trial_report_refresh SET pending=1,version=version+1 WHERE id=1")

def pending_refresh():
    with closing(db()) as c:
        row = c.execute("SELECT version,pending FROM trial_report_refresh WHERE id=1").fetchone()
    return row[0] if row and row[1] else None

def clear_refresh(version):
    with closing(db()) as c,c:
        c.execute("UPDATE trial_report_refresh SET pending=0 WHERE id=1 AND version=?",(version,))


def conclusion_notice(message_id):
    with closing(db()) as c:
        row=c.execute("SELECT notice_message FROM trial_conclusion_notices WHERE staff_message=?",(message_id,)).fetchone()
        return row[0] if row else None

def record_conclusion_notice(message_id,notice_id):
    with closing(db()) as c,c:
        c.execute("INSERT OR IGNORE INTO trial_conclusion_notices VALUES (?,?)",(message_id,notice_id))

def concluded_review(member_id,actor,deadline_start,deadline_end):
    with closing(db()) as c:
        rows=c.execute("""SELECT * FROM trial_lifecycle_events WHERE member_id=? AND actor=?
            AND pathway='kc' AND decision='concluded' AND staff_message IS NOT NULL
            AND deadline>=? AND deadline<?""",
            (member_id,actor,stamp(deadline_start),stamp(deadline_end))).fetchall()
    return rows[0] if len(rows)==1 else None

