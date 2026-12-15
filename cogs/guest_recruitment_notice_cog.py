"""Guest recruitment embed with activity-gated, low-frequency reminders."""
import datetime as dt
import logging
import sqlite3
from contextlib import closing

import discord
from discord.ext import commands, tasks
from novus_roles import GUILD_ID
from novus_brand_palette import CHAMPAGNE

logger = logging.getLogger("WOMBot")
KEY = "guest-recruitment-20261201-v1"
GUEST_CHANNEL = 1533249910525395054
APP_CHANNEL = 1537889319220551753
APP_MESSAGE = 1577123551306186765
REQ_MESSAGE = 1577123503990243449
REQUESTED = dt.datetime(2026,12,1,tzinfo=dt.timezone.utc)
TITLE = "✦ Interested in Joining Novus?"
FOOTER = "Novus Sync - Recruitment"
MIN_REPOST_AGE = dt.timedelta(days=7)
BURIAL_MESSAGES = 30  # Approximate a mobile scroll; only actual channel messages count.

def is_recruitment(message,bot_id):
    if message.author.id != bot_id:
        return False
    if ("Interested in Joining Novus?" in message.content
            and "Account Verification" in message.content
            and "Membership Applications" in message.content):
        return True
    return any(e.title==TITLE and e.footer.text==FOOTER for e in message.embeds)

def recruitment_payload(guild,bot_user,verify_url,app_url,req_url):
    embed=discord.Embed(title=TITLE,
        description="Looking for a PvM clan or just here to hang out? You're welcome at Novus.",
        color=discord.Color(CHAMPAGNE))
    embed.set_thumbnail(url=(guild.icon or bot_user.display_avatar).url)
    embed.add_field(name="Getting Started",
        value="1. Verify your RuneScape account.\n2. Review our membership requirements.\n3. Apply for membership.",inline=False)
    embed.add_field(name="Not quite there yet?",
        value="Choose KC Progression, the Raid Prep Program, or a Raid Trial. Staff can help you find the best fit. Use `!trial` for details.",inline=False)
    embed.set_footer(text=FOOTER)
    view=discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label="Verify Account",url=verify_url,row=0))
    view.add_item(discord.ui.Button(label="Membership Requirements",url=req_url,row=0))
    view.add_item(discord.ui.Button(label="Apply for Membership",url=app_url,row=0))
    return embed,view

class GuestRecruitmentNotice(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        with closing(sqlite3.connect("wom_multi.db",timeout=15)) as c,c:
            c.execute("CREATE TABLE IF NOT EXISTS guest_recruitment_deliveries (key TEXT PRIMARY KEY, channel_id INTEGER NOT NULL, message_id INTEGER NOT NULL)")
        self.deliver.start()

    def cog_unload(self):
        self.deliver.cancel()

    @tasks.loop(hours=6)
    async def deliver(self):
        try:
            with closing(sqlite3.connect("wom_multi.db",timeout=15)) as c:
                delivered=c.execute("SELECT message_id FROM guest_recruitment_deliveries WHERE key=? AND channel_id=?",(KEY,GUEST_CHANNEL)).fetchone()
            guild=self.bot.get_guild(GUILD_ID)
            if not guild or not guild.me:
                return
            channel=guild.get_channel(GUEST_CHANNEL) or await guild.fetch_channel(GUEST_CHANNEL)
            if not isinstance(channel,discord.TextChannel) or channel.guild.id!=GUILD_ID:
                logger.error("Guest recruitment target is not the configured Novus text channel")
                return
            verify=[ch for ch in guild.text_channels if ch.id==1533538493714792539]
            if len(verify)!=1:
                logger.warning("Guest recruitment withheld: verification channel not unique")
                return
            perms=channel.permissions_for(guild.me)
            if not (perms.send_messages and perms.read_message_history and perms.embed_links):
                logger.warning("Guest recruitment blocked by guest chat permissions")
                return
            verify_url=f"https://discord.com/channels/{guild.id}/{verify[0].id}"
            app_url=f"https://discord.com/channels/{guild.id}/{APP_CHANNEL}/{APP_MESSAGE}"
            req_url=f"https://discord.com/channels/{guild.id}/{APP_CHANNEL}/{REQ_MESSAGE}"
            embed,view=recruitment_payload(guild,self.bot.user,verify_url,app_url,req_url)
            msg=None
            previous_id=delivered[0] if delivered else None
            # The latest bot-owned recruitment post wins, including a send
            # that succeeded immediately before a restart/SQLite failure.
            async for candidate in channel.history(limit=100,after=REQUESTED,oldest_first=False):
                if is_recruitment(candidate,self.bot.user.id):
                    msg=candidate
                    break
            if previous_id and (msg is None or msg.id<previous_id):
                try:
                    existing=await channel.fetch_message(previous_id)
                    if is_recruitment(existing,self.bot.user.id):
                        msg=existing
                    else:
                        logger.error("Stored guest recruitment message failed identity check; refusing to overwrite")
                        return
                except discord.NotFound:
                    # Respect the previous post's age even if it was removed.
                    pass
            if msg is not None and (previous_id is None or msg.id>=previous_id):
                previous_id=msg.id
            repost=False
            if previous_id:
                now=dt.datetime.now(dt.timezone.utc)
                previous_time=discord.utils.snowflake_time(previous_id)
                if now-previous_time>=MIN_REPOST_AGE:
                    newer=0
                    async for candidate in channel.history(limit=BURIAL_MESSAGES,after=discord.Object(id=previous_id),oldest_first=False):
                        newer+=1
                    repost=newer>=BURIAL_MESSAGES
                # A missing/deleted prior post does not bypass the weekly
                # cooldown or justify bumping a quiet channel.
                if msg is None and not repost:
                    return
            expected=[("Verify Account",verify_url),("Membership Requirements",req_url),("Apply for Membership",app_url)]
            def correct(message):
                if message.author.id!=self.bot.user.id or message.content or len(message.embeds)!=1 or message.flags.suppress_embeds:
                    return False
                actual=message.embeds[0]
                fields=lambda e:[(f.name,f.value,f.inline) for f in e.fields]
                buttons=[(b.label,b.url) for ar in message.components for b in ar.children if getattr(b,"url",None)]
                return (actual.title==embed.title and actual.description==embed.description
                    and actual.color==embed.color and actual.footer.text==FOOTER
                    and fields(actual)==fields(embed) and bool(actual.thumbnail.url)
                    and buttons==expected)
            if msg is None or repost:
                msg=await channel.send(embed=embed,view=view,allowed_mentions=discord.AllowedMentions.none())
            elif not correct(msg):
                # Explicitly unsuppress: the original text post suppressed link previews.
                await msg.edit(content=None,embed=embed,view=view,suppress=False,allowed_mentions=discord.AllowedMentions.none())
            confirmed=await channel.fetch_message(msg.id)
            if not correct(confirmed):
                raise RuntimeError("Guest recruitment embed readback mismatch")
            with closing(sqlite3.connect("wom_multi.db",timeout=15)) as c,c:
                c.execute("INSERT OR REPLACE INTO guest_recruitment_deliveries VALUES (?,?,?)",(KEY,channel.id,msg.id))
            if repost or not delivered or confirmed.id!=delivered[0]:
                logger.info("Guest recruitment embed confirmed: %s (repost=%s)",confirmed.jump_url,repost)
        except Exception:
            logger.exception("Guest recruitment embed not confirmed")

    @deliver.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()

async def setup(bot):
    await bot.add_cog(GuestRecruitmentNotice(bot))
