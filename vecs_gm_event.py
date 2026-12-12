"""One-time, authorized Novus scheduled event. No commands or recurring jobs."""
import datetime as dt
import logging
import sqlite3
from zoneinfo import ZoneInfo
import discord

log = logging.getLogger(__name__)
GUILD = 1532817291048124466
KEY = "vecs-grandmaster-20261213"
TITLE = "Vecs | Road to Grandmaster"
START = dt.datetime(2026,12,13,18,tzinfo=ZoneInfo("America/New_York"))
END = START + dt.timedelta(hours=2)
LOCATION = "Corporeal Beast"
DESCRIPTION = "Join Vecs for his final 10 Corp KC on the road to Grandmaster Combat Achievements! (40/50 KC)\n\nFeel free to come and try to steal my KC ;)"

def matches(event):
    return (event.name == TITLE and event.start_time == START and event.end_time == END
            and event.location == LOCATION and event.description == DESCRIPTION)

async def publish(bot, database, *, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    if now >= START:
        return
    guild = bot.get_guild(GUILD)
    if guild is None or guild.id != GUILD or guild.me is None:
        log.warning("Vecs GM event: guild unavailable")
        return
    with sqlite3.connect(database,timeout=15) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS novus_one_time_events (request_id TEXT PRIMARY KEY, event_id INTEGER)")
        receipt=conn.execute("SELECT event_id FROM novus_one_time_events WHERE request_id=?",(KEY,)).fetchone()
    if receipt and receipt[0]:
        log.info("Vecs GM event previously verified event=%s",receipt[0])
        return
    events=await guild.fetch_scheduled_events()
    candidates=[e for e in events if e.name==TITLE or ("vecs" in e.name.casefold() and "grandmaster" in e.name.casefold())]
    if candidates:
        if len(candidates)!=1 or not matches(candidates[0]):
            log.warning("Vecs GM event: conflicting existing event; no new event created")
            return
        event=candidates[0]
    else:
        if not guild.me.guild_permissions.create_events:
            log.warning("Vecs GM event: missing Create Events permission")
            return
        with sqlite3.connect(database,timeout=15) as conn:
            reserved=conn.execute("INSERT OR IGNORE INTO novus_one_time_events(request_id) VALUES (?)",(KEY,)).rowcount
        if not reserved:
            log.warning("Vecs GM event: uncertain prior request; no duplicate created")
            return
        sent=await guild.create_scheduled_event(name=TITLE,start_time=START,end_time=END,
            entity_type=discord.EntityType.external,privacy_level=discord.PrivacyLevel.guild_only,
            location=LOCATION,description=DESCRIPTION)
        event=await guild.fetch_scheduled_event(sent.id)
        if not matches(event) or event.creator_id!=bot.user.id:
            raise ValueError("Vecs GM event readback mismatch")
    with sqlite3.connect(database,timeout=15) as conn:
        conn.execute("INSERT INTO novus_one_time_events VALUES (?,?) ON CONFLICT(request_id) DO UPDATE SET event_id=excluded.event_id",(KEY,event.id))
    log.info("Vecs GM event verified event=%s url=https://discord.com/events/%s/%s",event.id,GUILD,event.id)
