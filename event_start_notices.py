"""Durable, silent general-chat notices for verified scheduled events."""
import sqlite3
from contextlib import closing
from datetime import timedelta

import discord

GUILD_ID = 1532817291048124466
GENERAL_CHAT_ID = 1532817292205883514
CATCH_UP = timedelta(minutes=5)


def notice_due(event, now, bot_id):
    return (event.creator_id == bot_id
            and event.status in (discord.EventStatus.scheduled, discord.EventStatus.active)
            and event.start_time <= now < event.start_time + CATCH_UP
            and (event.end_time is None or now < event.end_time))


def reserve_notice(database, event_id):
    # Reserve before the API request; uncertain delivery is never retried blindly.
    with closing(sqlite3.connect(database, timeout=15)) as conn, conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS event_start_notices (
            event_id INTEGER PRIMARY KEY, message_id INTEGER)""")
        return conn.execute("INSERT OR IGNORE INTO event_start_notices(event_id) VALUES (?)",
                            (event_id,)).rowcount == 1


async def send_start_notice(guild, database, event, content):
    if guild.id != GUILD_ID:
        return False
    channel = await guild.fetch_channel(GENERAL_CHAT_ID)
    if not isinstance(channel, discord.TextChannel) or channel.id != GENERAL_CHAT_ID or channel.guild.id != GUILD_ID:
        raise ValueError("General chat destination mismatch")
    perms = channel.permissions_for(guild.me)
    if not (perms.view_channel and perms.send_messages):
        raise ValueError("General chat permissions unavailable")
    if not reserve_notice(database, event.id):
        return False
    message = await channel.send(content=content, allowed_mentions=discord.AllowedMentions.none(),
                                 suppress_embeds=True, silent=True)
    with closing(sqlite3.connect(database, timeout=15)) as conn, conn:
        conn.execute("UPDATE event_start_notices SET message_id=? WHERE event_id=?",
                     (message.id, event.id))
    return True
