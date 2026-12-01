"""One-time staff-requested guest recruitment message, without mass mentions."""
import datetime as dt
import logging
import sqlite3
from contextlib import closing

import discord
from discord.ext import commands, tasks
from novus_roles import GUILD_ID

logger = logging.getLogger("WOMBot")
KEY = "guest-recruitment-20261201-v1"
GUEST_CHANNEL = 1533249910525395054
APP_CHANNEL = 1537889319220551753
APP_MESSAGE = 1577123551306186765
REQUESTED = dt.datetime(2026,12,1,tzinfo=dt.timezone.utc)

class GuestRecruitmentNotice(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        with closing(sqlite3.connect("wom_multi.db",timeout=15)) as c,c:
            c.execute("CREATE TABLE IF NOT EXISTS guest_recruitment_deliveries (key TEXT PRIMARY KEY, channel_id INTEGER NOT NULL, message_id INTEGER NOT NULL)")
        self.deliver.start()

    def cog_unload(self):
        self.deliver.cancel()

    @tasks.loop(minutes=5)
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
            if delivered:
                try:
                    existing=await channel.fetch_message(delivered[0])
                    if existing.author.id==self.bot.user.id and "Interested in Joining Novus?" in existing.content and str(APP_MESSAGE) in existing.content:
                        logger.info("Guest recruitment already delivered: %s",existing.jump_url)
                        self.deliver.stop()
                        return
                except discord.NotFound:
                    pass
            verify=[ch for ch in guild.text_channels if ch.name=="welcome-and-verify"]
            if len(verify)!=1:
                logger.warning("Guest recruitment withheld: verification channel not unique")
                return
            perms=channel.permissions_for(guild.me)
            if not (perms.send_messages and perms.read_message_history):
                logger.warning("Guest recruitment blocked by guest chat permissions")
                return
            # A moved/deleted application panel must not block the entire post.
            # The canonical join-novus channel is a valid fallback.
            app_url=f"https://discord.com/channels/{guild.id}/{APP_CHANNEL}/{APP_MESSAGE}"
            app=guild.get_channel(APP_CHANNEL)
            if isinstance(app,discord.TextChannel):
                try:
                    panel=await app.fetch_message(APP_MESSAGE)
                    app_url=panel.jump_url
                except discord.HTTPException:
                    logger.warning("Application panel not readable; using staff-confirmed message URL")
            text=(
                "## ✦ Interested in Joining Novus?\n\n"
                "Whether you're here to hang out or looking for a long-term PvM clan, we encourage you to get involved!\n\n"
                "**Account Verification**\n"
                f"• [Verify your RuneScape account](https://discord.com/channels/{guild.id}/{verify[0].id}) to get started.\n\n"
                "**Membership Applications**\n"
                "• Use `!reqs` to view our membership requirements.\n"
                "• Don't quite meet the requirements? We offer alternative trial pathways to help you get there.\n"
                f"• [Apply for Membership]({app_url})\n\n"
                "Feel free to reach out to staff with any questions!"
            )
            msg=None
            async for candidate in channel.history(limit=100,after=REQUESTED):
                if candidate.author.id==self.bot.user.id and "Interested in Joining Novus?" in candidate.content and "Account Verification" in candidate.content and "Membership Applications" in candidate.content:
                    msg=candidate
                    break
            if msg is None:
                msg=await channel.send(text,allowed_mentions=discord.AllowedMentions.none(),suppress_embeds=True)
            elif msg.content!=text:
                await msg.edit(content=text,allowed_mentions=discord.AllowedMentions.none(),suppress=True)
            confirmed=await channel.fetch_message(msg.id)
            if confirmed.author.id!=self.bot.user.id or confirmed.content!=text:
                raise RuntimeError("Guest recruitment notice readback mismatch")
            with closing(sqlite3.connect("wom_multi.db",timeout=15)) as c,c:
                c.execute("INSERT OR REPLACE INTO guest_recruitment_deliveries VALUES (?,?,?)",(KEY,channel.id,msg.id))
            logger.info("Guest recruitment notice confirmed channel=%s message=%s",channel.id,msg.id)
            self.deliver.stop()
        except Exception:
            logger.exception("Guest recruitment notice not confirmed")

    @deliver.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()

async def setup(bot):
    await bot.add_cog(GuestRecruitmentNotice(bot))
