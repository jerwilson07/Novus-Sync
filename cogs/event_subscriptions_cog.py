"""One-time default Events subscription for full and trial members."""
import asyncio
import logging
import sqlite3
import discord
from discord.ext import commands
from novus_roles import ROLE_IDS,GUILD_ID
from event_mentions import EVENTS_ROLE_ID

log=logging.getLogger(__name__)
DB="wom_multi.db"
ASSIGN_CHANNEL=1532961221698129990  # legacy recovery only
LFG_CHANNEL=1532828125048733777
ELIGIBLE={ROLE_IDS["member"],ROLE_IDS["trial member"]}
TITLE="Event Notifications"
REDUNDANT_PANEL_ID=1581206202497368095
EVENT_CHANNEL=1541481139204784208

def eligible(member):
    return member.guild.id==GUILD_ID and not member.bot and bool(ELIGIBLE & {r.id for r in member.roles})

def initialize():
    with sqlite3.connect(DB,timeout=15) as c:
        c.execute("CREATE TABLE IF NOT EXISTS event_defaults (discord_id INTEGER PRIMARY KEY,state TEXT NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS event_preference_panel (singleton INTEGER PRIMARY KEY CHECK(singleton=1),message_id INTEGER)")

def state(mid):
    with sqlite3.connect(DB,timeout=15) as c:
        row=c.execute("SELECT state FROM event_defaults WHERE discord_id=?",(mid,)).fetchone()
        return row[0] if row else None

def reserve(mid,value):
    with sqlite3.connect(DB,timeout=15) as c:
        return bool(c.execute("INSERT OR IGNORE INTO event_defaults VALUES (?,?)",(mid,value)).rowcount)

def record(mid,value):
    with sqlite3.connect(DB,timeout=15) as c:
        c.execute("INSERT INTO event_defaults VALUES (?,?) ON CONFLICT(discord_id) DO UPDATE SET state=excluded.state",(mid,value))

def manageable(guild):
    role=guild.get_role(EVENTS_ROLE_ID)
    me=guild.me
    if guild.id!=GUILD_ID or role is None or role.managed or me is None or not me.guild_permissions.manage_roles or role>=me.top_role:
        return None
    return role

class EventSubscriptions(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.lock=asyncio.Lock()
        self.ready=False
        self.running=False
    async def cog_load(self):
        initialize()
    async def grant_default(self,member):
        if not eligible(member):
            return "ineligible"
        async with self.lock:
            if state(member.id) is not None:
                return "handled"
            role=manageable(member.guild)
            if role is None:
                return "unavailable"
            fresh=await member.guild.fetch_member(member.id)
            if not eligible(fresh):
                return "ineligible"
            if role in fresh.roles:
                reserve(fresh.id,"already-enabled")
                return "already-enabled"
            if not reserve(fresh.id,"granting"):
                return "handled"
            try:
                await fresh.add_roles(role,reason="Novus one-time default Events subscription")
                confirmed=await fresh.guild.fetch_member(fresh.id)
                if role not in confirmed.roles:
                    return "unverified"
                record(fresh.id,"default-enabled")
                return "granted"
            except discord.HTTPException:
                log.exception("Events default grant uncertain member=%s",fresh.id)
                return "unverified"
    @commands.Cog.listener()
    async def on_member_update(self,before,after):
        if self.ready and eligible(after) and not eligible(before):
            try:
                await self.grant_default(after)
            except Exception:
                log.exception("Events default transition failed member=%s",after.id)
    @commands.Cog.listener()
    async def on_member_join(self,member):
        if self.ready and eligible(member):
            try:
                await self.grant_default(member)
            except Exception:
                log.exception("Events default join failed member=%s",member.id)
    async def ensure_panel(self,guild):
        """Verify notification access in the new destination or during legacy migration."""
        for channel_id in (LFG_CHANNEL,ASSIGN_CHANNEL,LFG_CHANNEL):
            try:
                if await self.ensure_panel_in(guild,channel_id):
                    return True
            except discord.NotFound:
                continue
        return False

    async def ensure_panel_in(self,guild,channel_id):
        channel=await guild.fetch_channel(channel_id)
        if not isinstance(channel,discord.TextChannel) or channel.id!=channel_id or channel.guild.id!=GUILD_ID:
            return False
        perms=channel.permissions_for(guild.me)
        if not all(getattr(perms,key,False) for key in ("view_channel","read_message_history")):
            return False
        for rid in ELIGIBLE:
            role=guild.get_role(rid)
            if role is None:
                return False
            effective=channel.permissions_for(role)
            if not all(getattr(effective,key,False) for key in ("view_channel","read_message_history")):
                log.warning("Events rollout withheld: notification channel inaccessible channel=%s role=%s",channel_id,rid)
                return False
        def existing_reaction_card(msg):
            if (not msg.author.bot or len(msg.embeds)!=1 or getattr(msg,"components",None)
                    or msg.id==REDUNDANT_PANEL_ID):
                return False
            embed=msg.embeds[0]
            return ((embed.title or "").strip().lstrip("🎉 ").strip()==TITLE
                    and "react below" in (embed.description or "").casefold()
                    and any(str(r.emoji)=="🎉" for r in msg.reactions))
        # Native panel is the successor; continue granting defaults after MEE6 is retired.
        from cogs.notification_roles_cog import is_native_panel, is_unified_panel
        cards=[]
        native=False
        async for msg in channel.history(limit=None):
            if existing_reaction_card(msg):
                cards.append(msg)
            if is_native_panel(msg,self.bot.user.id,"community") or is_unified_panel(msg,self.bot.user.id):
                native=True
        if native:
            return True
        if channel_id!=ASSIGN_CHANNEL:
            return False
        if len(cards)!=1:
            log.warning("Events rollout withheld: existing reaction card count=%s",len(cards))
            return False
        log.info("Existing Events reaction role card verified channel=%s message=%s author=%s",
                 channel.id,cards[0].id,cards[0].author.id)
        # The single redundant message was created by this bot. Delete only
        # that exact message after verifying its original component IDs.
        try:
            redundant=await channel.fetch_message(REDUNDANT_PANEL_ID)
        except discord.NotFound:
            return True
        if (redundant.author.id!=self.bot.user.id or getattr(redundant,"webhook_id",None)
                or len(redundant.embeds)!=1 or redundant.embeds[0].title!=TITLE
                or {getattr(c,"custom_id",None) for row in redundant.components for c in row.children}
                   !={"novus:events:enable","novus:events:disable"}):
            log.warning("Redundant Events panel identity mismatch; left untouched")
            return False
        await redundant.delete()
        try:
            await channel.fetch_message(REDUNDANT_PANEL_ID)
        except discord.NotFound:
            log.info("Redundant Events button panel removed message=%s",REDUNDANT_PANEL_ID)
            return True
        raise ValueError("Redundant Events panel deletion could not be verified")

    @commands.Cog.listener()
    async def on_ready(self):
        if self.running:
            return
        self.running=True
        try:
            guild=self.bot.get_guild(GUILD_ID)
            if guild is None or manageable(guild) is None:
                log.warning("Events rollout withheld: role not manageable")
                return
            if not await self.ensure_panel(guild):
                log.warning("Events rollout withheld: existing reaction role unavailable")
                return
            self.ready=True
            counts={}
            async for member in guild.fetch_members(limit=None):
                if not eligible(member):
                    continue
                try:
                    result=await self.grant_default(member)
                except Exception:
                    log.exception("Events rollout failed member=%s",member.id)
                    result="failed"
                counts[result]=counts.get(result,0)+1
            log.info("Events default rollout complete %s",counts)
        except Exception:
            log.exception("Events default rollout incomplete")
        finally:
            self.running=False

async def setup(bot):
    await bot.add_cog(EventSubscriptions(bot))
