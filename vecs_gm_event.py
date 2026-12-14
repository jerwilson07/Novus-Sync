"""One-time, authorized Novus scheduled event. No commands or recurring jobs."""
import datetime as dt
import logging
import sqlite3
from zoneinfo import ZoneInfo
import discord
from event_mentions import event_announcement_mentions

log = logging.getLogger(__name__)
GUILD = 1532817291048124466
EVENTS_CHANNEL = 1541481139204784208
KEY = "vecs-grandmaster-20261213"
TITLE = "Vecs | Road to Grandmaster"
START = dt.datetime(2026,12,13,18,tzinfo=ZoneInfo("America/New_York"))
END = START + dt.timedelta(hours=2)
LEGACY_LOCATION = "Corporeal Beast"
LOCATION = "Corporeal Beast | W346"
LIVE_EVENT_ID = 1581201034423050241
LIVE_MESSAGE_ID = 1581201417258143817
DESCRIPTION = "Join Vecs for his final 10 Corp KC on the road to Grandmaster Combat Achievements! (40/50 KC)\n\nFeel free to come and try to steal my KC ;)"

def matches(event, *, location=LOCATION):
    return (event.name == TITLE and event.start_time == START and event.end_time == END
            and event.location == location and event.description == DESCRIPTION)

async def update_location(bot,guild,event):
    if matches(event):
        return event
    if (event.id != LIVE_EVENT_ID or event.creator_id != bot.user.id
            or not matches(event,location=LEGACY_LOCATION)):
        return event
    await event.edit(location=LOCATION,reason="Authorized World 346 location update")
    updated=await guild.fetch_scheduled_event(event.id)
    if not matches(updated):
        raise ValueError("GM event location readback mismatch")
    log.info("Vecs GM event world updated event=%s location=%s",updated.id,updated.location)
    return updated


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
        event=await guild.fetch_scheduled_event(receipt[0])
        event=await update_location(bot,guild,event)
        if not matches(event):
            log.warning("Vecs GM event changed; announcement withheld")
            return
        await announce(bot,guild,database,event)
        return
    events=await guild.fetch_scheduled_events()
    candidates=[e for e in events if e.name==TITLE or ("vecs" in e.name.casefold() and "grandmaster" in e.name.casefold())]
    if candidates:
        if len(candidates)==1:
            candidates[0]=await update_location(bot,guild,candidates[0]) if getattr(candidates[0],'id',None)==LIVE_EVENT_ID else candidates[0]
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
    await announce(bot,guild,database,event)


async def announce(bot,guild,database,event):
    """Send a single linked #events announcement, recover it after restart."""
    if guild.id!=GUILD or not matches(event):
        raise ValueError("Unverified GM event")
    url=f"https://discord.com/events/{GUILD}/{event.id}"
    with sqlite3.connect(database,timeout=15) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS novus_one_time_event_posts (request_id TEXT PRIMARY KEY, message_id INTEGER)")
        receipt=conn.execute("SELECT message_id FROM novus_one_time_event_posts WHERE request_id=?",(KEY,)).fetchone()
    channel=await guild.fetch_channel(EVENTS_CHANNEL)
    if not isinstance(channel,discord.TextChannel) or channel.guild.id!=GUILD or channel.id!=EVENTS_CHANNEL:
        raise ValueError("GM announcement destination mismatch")
    perms=channel.permissions_for(guild.me)
    if not all(getattr(perms,name,False) for name in ("view_channel","read_message_history","send_messages","embed_links")):
        log.warning("Vecs GM announcement: missing #events permissions")
        return

    def linked(message):
        return url in (message.content or "") or any(
            url==embed.url or url in (embed.description or "")
            or any(url in field.value for field in embed.fields)
            for embed in message.embeds)
    if receipt and receipt[0]:
        message=await channel.fetch_message(receipt[0])
        if message.author.id!=bot.user.id or not linked(message):
            raise ValueError("GM announcement receipt mismatch")
    else:
        existing=[m async for m in channel.history(limit=None,after=START-dt.timedelta(days=3)) if linked(m)]
        if existing:
            if len(existing)!=1:
                log.warning("Vecs GM announcement: multiple existing links; no duplicate sent")
                return
            message=existing[0]
            # A manual announcement already linking this event satisfies the
            # request; never post a competing announcement.
            if message.author.id!=bot.user.id:
                log.info("Vecs GM announcement already linked by staff message=%s",message.id)
                return
        else:
            with sqlite3.connect(database,timeout=15) as conn:
                reserved=conn.execute("INSERT OR IGNORE INTO novus_one_time_event_posts(request_id) VALUES (?)",(KEY,)).rowcount
            if not reserved:
                log.warning("Vecs GM announcement: uncertain prior send; no duplicate")
                return
            card=discord.Embed(title=TITLE,color=0xEAC17B,
                description=f"{DESCRIPTION}\n\n**When:** <t:{int(START.timestamp())}:F>\n**Where:** {LOCATION}\n[View Event / Interested]({url})")
            sent=await channel.send(embed=card,**event_announcement_mentions(guild,channel))
            message=await channel.fetch_message(sent.id)
            if message.author.id!=bot.user.id or not linked(message):
                raise ValueError("GM announcement readback mismatch")
        with sqlite3.connect(database,timeout=15) as conn:
            conn.execute("INSERT INTO novus_one_time_event_posts VALUES (?,?) ON CONFLICT(request_id) DO UPDATE SET message_id=excluded.message_id",(KEY,message.id))
    if message.id==LIVE_MESSAGE_ID and event.id==LIVE_EVENT_ID:
        if (message.author.id!=bot.user.id or getattr(message,"webhook_id",None)
                or len(message.embeds)!=1 or message.embeds[0].title!=TITLE):
            raise ValueError("GM announcement edit identity mismatch")
        old=message.embeds[0]
        legacy=f"**Where:** {LEGACY_LOCATION}\n"
        if legacy in (old.description or ""):
            card=old.copy()
            card.description=old.description.replace(legacy,f"**Where:** {LOCATION}\n",1)
            await message.edit(embed=card,allowed_mentions=discord.AllowedMentions.none())
            message=await channel.fetch_message(message.id)
            if len(message.embeds)!=1 or message.embeds[0].description!=card.description or not linked(message):
                raise ValueError("GM announcement world readback mismatch")
            log.info("Vecs GM announcement world updated message=%s",message.id)
    log.info("Vecs GM announcement verified channel=%s message=%s url=https://discord.com/channels/%s/%s/%s",channel.id,message.id,GUILD,channel.id,message.id)
