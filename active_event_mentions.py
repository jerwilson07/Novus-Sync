"""Bounded, authorized cleanup of existing active event announcements only."""
import datetime as dt
import logging
import re
import discord
from event_mentions import GUILD_ID, EVENTS_CHANNEL_ID, EVENTS_ROLE_ID
from novus_roles import ROLE_IDS

log=logging.getLogger(__name__)
EXPIRES=dt.datetime(2026,12,15,5,tzinfo=dt.timezone.utc)
MENTION=f"<@&{EVENTS_ROLE_ID}>"
REPLACED={EVENTS_ROLE_ID,ROLE_IDS["member"],ROLE_IDS["trial member"]}
ROLE_TAGS=re.compile(r"<@&("+"|".join(str(i) for i in sorted(REPLACED))+r")>")
EVENT_LINK=re.compile(r"https://discord\.com/events/([0-9]+)/([0-9]+)(?![0-9])")
WOM_LINK=re.compile(r"https://wiseoldman\.net/competitions/([0-9]+)(?![0-9])")
WEEKLY_TITLE=re.compile(r"^(?:BOTW|ROTW|Boss of the Week|Raid of the Week)(?:$|[\s|:&-])",re.I)

def revised_content(content):
    remaining=ROLE_TAGS.sub("",content or "").strip()
    return MENTION+("\n"+remaining if remaining else "")

def active_event_links(events,now):
    return {e.id:e for e in events if e.end_time and e.end_time>now
            and e.status in (discord.EventStatus.scheduled,discord.EventStatus.active)}

def matching_announcement(message,events):
    # Only ordinary single-embed event announcements. Do not edit winner
    # claims, components-only posts, or general chat/recruitment messages.
    if len(message.embeds)!=1 or getattr(message,"components",None):
        return False
    card=message.embeds[0]
    title=card.title or ""
    body="\n".join([message.content or "",card.url or "",card.description or "",
                   *(field.value for field in card.fields)])
    direct={int(eid) for gid,eid in EVENT_LINK.findall(body) if int(gid)==GUILD_ID}
    for eid in direct & events.keys():
        event=events[eid]
        if title==event.name or WEEKLY_TITLE.match(title):
            return True
    if WEEKLY_TITLE.match(title):
        ids=set(WOM_LINK.findall(body))
        if ids:
            known=set()
            for event in events.values():
                if WEEKLY_TITLE.match(event.name):
                    known.update(WOM_LINK.findall((event.location or "")+"\n"+(event.description or "")))
            return ids<=known
    return False

async def reconcile(bot,*,now=None):
    now=now or dt.datetime.now(dt.timezone.utc)
    if now>=EXPIRES:
        return
    guild=bot.get_guild(GUILD_ID)
    if guild is None or guild.id!=GUILD_ID or guild.me is None or not guild.get_role(EVENTS_ROLE_ID):
        log.warning("Active event role migration: guild or Events role unavailable")
        return
    channel=await guild.fetch_channel(EVENTS_CHANNEL_ID)
    if not isinstance(channel,discord.TextChannel) or channel.id!=EVENTS_CHANNEL_ID or channel.guild.id!=GUILD_ID:
        raise ValueError("Event migration destination mismatch")
    perms=channel.permissions_for(guild.me)
    if not perms.view_channel or not perms.read_message_history:
        log.warning("Active event role migration: history unavailable")
        return
    active=active_event_links(await guild.fetch_scheduled_events(),now)
    edited=unchanged=foreign=failed=0
    async for msg in channel.history(limit=None,after=now-dt.timedelta(days=30)):
        if not matching_announcement(msg,active):
            continue
        if msg.author.id!=bot.user.id or getattr(msg,"webhook_id",None):
            foreign+=1
            continue
        new=revised_content(msg.content)
        if new==msg.content:
            unchanged+=1
            continue
        try:
            # Never send a new message or allow notifications on an edit.
            await msg.edit(content=new,allowed_mentions=discord.AllowedMentions.none())
            check=await channel.fetch_message(msg.id)
            if check.content!=new or check.author.id!=bot.user.id:
                raise ValueError("Event announcement readback mismatch")
            edited+=1
            log.info("Active event role migration verified message=%s",msg.id)
        except Exception:
            failed+=1
            log.exception("Active event role migration failed message=%s",msg.id)
    log.info("Active event role migration complete active=%s edited=%s unchanged=%s foreign=%s failed=%s",
             len(active),edited,unchanged,foreign,failed)
