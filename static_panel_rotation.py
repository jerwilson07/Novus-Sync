"""Once-daily verified replacement of explicitly allowlisted static panels.

The caller supplies exact identity/contents and the send operation. Never use
for tickets, live results, ballots, or panels with ID-dependent links.
"""
import sqlite3
from contextlib import closing
from zoneinfo import ZoneInfo

import discord

ET = ZoneInfo("America/New_York")


def safe_static(message, matches, *, pinned):
    return (matches(message) and not getattr(message, "webhook_id", None)
            and not getattr(message, "attachments", ())
            and not getattr(message, "reactions", ())
            and not getattr(message, "reference", None)
            and not getattr(message, "thread", None)
            and not getattr(getattr(message, "flags", None), "has_thread", False)
            and getattr(message, "type", discord.MessageType.default) == discord.MessageType.default
            and (not pinned or message.pinned))


async def rotate_edited_static_panel(database, key, channel, *, candidates, matches, send, now):
    """Check each ET day at 3 PM; reserve before sending; retire only after readback."""
    local = now.astimezone(ET)
    if local.hour != 15:
        return "not_due"
    day = local.date().isoformat()

    def read():
        with closing(sqlite3.connect(database, timeout=15)) as conn, conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS static_panel_rotation (
                key TEXT PRIMARY KEY, day TEXT NOT NULL, state TEXT NOT NULL,
                old_id INTEGER, old_edited TEXT, new_id INTEGER)""")
            return conn.execute("SELECT day,state,old_id,old_edited,new_id FROM static_panel_rotation WHERE key=?", (key,)).fetchone()

    def finish(state):
        with closing(sqlite3.connect(database, timeout=15)) as conn, conn:
            conn.execute("INSERT INTO static_panel_rotation(key,day,state) VALUES (?,?,?) "
                         "ON CONFLICT(key) DO UPDATE SET day=excluded.day,state=excluded.state",
                         (key, day, state))

    row = read()
    if row and row[1] == "reserved":
        # The HTTP send may have happened. Do not create another panel or delete
        # an old one without the exact returned new message ID.
        return "held_uncertain_send"
    if row and row[1] == "sent":
        old_id, old_edited, new_id = row[2:]
    else:
        if row and row[0] == day:
            return "checked"
        found = await candidates()
        if len(found) != 1:
            finish("withheld")
            return "withheld"
        old = await channel.fetch_message(found[0].id)
        if not safe_static(old, matches, pinned=True):
            finish("withheld")
            return "withheld"
        if old.edited_at is None:
            finish("unchanged")
            return "unchanged"
        old_id, old_edited = old.id, old.edited_at.isoformat()
        with closing(sqlite3.connect(database, timeout=15)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            prior = conn.execute("SELECT day,state FROM static_panel_rotation WHERE key=?", (key,)).fetchone()
            if prior and (prior[0] == day or prior[1] in ("reserved","sent")):
                return "checked"
            conn.execute("INSERT INTO static_panel_rotation VALUES (?,?,'reserved',?,?,NULL) "
                         "ON CONFLICT(key) DO UPDATE SET day=excluded.day,state='reserved',"
                         "old_id=excluded.old_id,old_edited=excluded.old_edited,new_id=NULL",
                         (key, day, old_id, old_edited))
        new = await send()
        new_id = new.id
        if new_id == old_id:
            raise ValueError("A replacement must be a new message")
        with closing(sqlite3.connect(database, timeout=15)) as conn, conn:
            changed = conn.execute("UPDATE static_panel_rotation SET state='sent',new_id=? "
                                   "WHERE key=? AND state='reserved' AND old_id=? AND day=?",
                                   (new_id, key, old_id, day)).rowcount
            if changed != 1:
                raise ValueError("Static panel rotation reservation changed")

    new = await channel.fetch_message(new_id)
    if new.id != new_id or new.edited_at is not None or not safe_static(new, matches, pinned=False):
        raise ValueError("New static panel failed exact readback; old panel retained")
    if not new.pinned:
        await new.pin(reason="Daily edited static panel replacement")
    new = await channel.fetch_message(new_id)
    if new.id != new_id or new.edited_at is not None or not safe_static(new, matches, pinned=True):
        raise ValueError("Replacement pin/readback failed; old panel retained")
    try:
        old = await channel.fetch_message(old_id)
    except discord.NotFound:
        old = None
    if old is not None:
        if (old.id != old_id or not safe_static(old, matches, pinned=True)
                or old.edited_at is None or old.edited_at.isoformat() != old_edited):
            raise ValueError("Original panel changed; retaining it for staff review")
        await old.delete()
        try:
            await channel.fetch_message(old_id)
        except discord.NotFound:
            pass
        else:
            raise ValueError("Original panel retirement was not verified")
    finish("done")
    return "replaced"
