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
ASSIGN_CHANNEL=1532961221698129990
ELIGIBLE={ROLE_IDS["member"],ROLE_IDS["trial member"]}
TITLE="Event Notifications"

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

class PreferenceView(discord.ui.View):
    def __init__(self,cog):
        super().__init__(timeout=None)
        self.cog=cog
    @discord.ui.button(label="Enable Events",style=discord.ButtonStyle.success,custom_id="novus:events:enable")
    async def enable(self,interaction,button):
        await self.cog.preference(interaction,True)
    @discord.ui.button(label="Disable Events",style=discord.ButtonStyle.secondary,custom_id="novus:events:disable")
    async def disable(self,interaction,button):
        await self.cog.preference(interaction,False)

class EventSubscriptions(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.lock=asyncio.Lock()
        self.ready=False
        self.running=False
        self.view=PreferenceView(self)
    async def cog_load(self):
        initialize()
        self.bot.add_view(self.view)
    def cog_unload(self):
        self.view.stop()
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
    async def preference(self,interaction,enable):
        if interaction.guild_id!=GUILD_ID or interaction.channel_id!=ASSIGN_CHANNEL:
            await interaction.response.send_message("Use this control in Novus Assign Roles.",ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        async with self.lock:
            try:
                guild=interaction.guild
                role=manageable(guild)
                member=await guild.fetch_member(interaction.user.id)
                if role is None or not eligible(member):
                    await interaction.followup.send("Available to Novus full and trial members when the Events role is manageable.",ephemeral=True)
                    return
                record(member.id,"user-enabled" if enable else "user-disabled")
                if enable and role not in member.roles:
                    await member.add_roles(role,reason="Member enabled Events notifications")
                elif not enable and role in member.roles:
                    await member.remove_roles(role,reason="Member disabled Events notifications")
                fresh=await guild.fetch_member(member.id)
                if (role in fresh.roles)!=enable:
                    raise ValueError("Events preference readback mismatch")
            except Exception:
                log.exception("Events preference failed user=%s",interaction.user.id)
                await interaction.followup.send("Role change could not be confirmed. Please try again.",ephemeral=True)
                return
            await interaction.followup.send("Event notifications enabled." if enable else "Event notifications disabled.",ephemeral=True)
    async def ensure_panel(self,guild):
        channel=await guild.fetch_channel(ASSIGN_CHANNEL)
        if not isinstance(channel,discord.TextChannel) or channel.id!=ASSIGN_CHANNEL or channel.guild.id!=GUILD_ID:
            raise ValueError("Assign Roles destination mismatch")
        perms=channel.permissions_for(guild.me)
        if not all(getattr(perms,key,False) for key in ("view_channel","read_message_history","send_messages","embed_links")):
            return False
        # Both membership roles must be able to reach the opt-out controls.
        for rid in ELIGIBLE:
            member_role=guild.get_role(rid)
            if member_role is None or not channel.permissions_for(member_role).view_channel:
                log.warning("Events rollout withheld: Assign Roles inaccessible to role=%s",rid)
                return False
        def matches(msg):
            return (msg.author.id==self.bot.user.id and not getattr(msg,"webhook_id",None)
                and len(msg.embeds)==1 and msg.embeds[0].title==TITLE
                and {getattr(c,"custom_id",None) for row in msg.components for c in row.children}
                    =={"novus:events:enable","novus:events:disable"})
        with sqlite3.connect(DB,timeout=15) as c:
            saved=c.execute("SELECT message_id FROM event_preference_panel WHERE singleton=1").fetchone()
        if saved and saved[0]:
            return matches(await channel.fetch_message(saved[0]))
        existing=[msg async for msg in channel.history(limit=None) if matches(msg)]
        if len(existing)>1:
            raise ValueError("Multiple Events preference panels")
        if existing:
            msg=existing[0]
        else:
            with sqlite3.connect(DB,timeout=15) as c:
                reserved=c.execute("INSERT OR IGNORE INTO event_preference_panel(singleton) VALUES (1)").rowcount
            if not reserved:
                return False
            sent=await channel.send(embed=discord.Embed(title=TITLE,color=0x00A8E1,
                description="Events notifications are enabled by default for full and trial members. You can turn them off or back on here at any time."),
                view=self.view,allowed_mentions=discord.AllowedMentions.none())
            msg=await channel.fetch_message(sent.id)
            if not matches(msg):
                raise ValueError("Events preference panel readback failed")
        with sqlite3.connect(DB,timeout=15) as c:
            c.execute("INSERT INTO event_preference_panel VALUES (1,?) ON CONFLICT(singleton) DO UPDATE SET message_id=excluded.message_id",(msg.id,))
        log.info("Events preference panel verified channel=%s message=%s",channel.id,msg.id)
        return True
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
                log.warning("Events rollout withheld: opt-out panel unavailable")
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
