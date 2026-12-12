"""Approved static Novus channel-name migration; no permission or content edits."""
import logging
import asyncio
import discord
from discord.ext import commands
log = logging.getLogger(__name__)
GUILD = 1532817291048124466
# Exact existing channel IDs; never match arbitrary names or dynamic tickets.
TARGETS = {
    1534250518107390067: ("osrs-news", "osrs-updates", "📰│osrs-updates"),
    1537889319220551753: ("join-novus", "join-novus", "📝│join-novus"),
    1541481139204784208: ("events", "events", "📆│events"),
    1532825814679289996: ("event-planning", "event-planning", "📆│event-planning"),
    1545859377586511964: ("tob-guide", "tob-guide", "🩸│tob-guide"),
    1548732915196764261: ("toa-guide", "toa-guide", "🏜️│toa-guide"),
    1549546540761350154: ("tob-talk", "tob-talk", "🩸│tob-talk"),
    1533242281014853733: ("misc-lfg", "misc-lfg", "🔎│misc-lfg"),
    1532824813016580266: ("landing-pad", "landing-pad", "🚪│landing-pad"),
    1533538493714792539: ("welcome-and-verify", "welcome-and-verify", "✅│welcome-and-verify"),
    1533481323883401216: ("support-hub", "support-hub", "🛟│support-hub"),
    1532835276567613531: ("mod-chat", "mod-chat", "⚖️│mod-chat"),
    1532825723511767246: ("council-chat", "council-chat", "🛡️│council-chat"),
    1537471387365544047: ("cox-talk", "cox-talk", "🐍│cox-talk"),
    1537471262962491464: ("cox-gear", "cox-gear", "🐍│cox-gear"),
    1537471567649439775: ("toa-talk", "toa-talk", "🏜️│toa-talk"),
    1532995208822784090: ("ironman", "ironman", "⚒️│ironman"),
    1532828125048733777: ("create-lfg", "create-lfg", "➕│create-lfg"),
}

FORUM_IDS = {1545859377586511964, 1548732915196764261}
NAME_GUARD_IDS = FORUM_IDS | {1533242281014853733, 1549546540761350154} | {1532824813016580266, 1533538493714792539, 1533481323883401216, 1532835276567613531, 1532825723511767246, 1537471387365544047, 1537471262962491464, 1537471567649439775, 1532995208822784090, 1532828125048733777}

class ApprovedChannelMigration(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.task = asyncio.create_task(self.run())

    def cog_unload(self):
        self.task.cancel()

    async def run(self):
        await self.bot.wait_until_ready()
        guild = self.bot.get_guild(GUILD)
        if guild is None:
            log.error("Approved channel migration: guild unavailable")
            return
        for cid, (old, base, target) in TARGETS.items():
            try:
                channel = await self.bot.fetch_channel(cid)
                expected_type = discord.ForumChannel if cid in FORUM_IDS else discord.TextChannel
                if not isinstance(channel, expected_type) or channel.guild.id != GUILD:
                    raise ValueError("Channel identity mismatch")
                if channel.name == target:
                    log.info("Approved channel rename verified id=%s name=%s",cid,target)
                    continue
                if cid in NAME_GUARD_IDS and channel.name.split("│")[-1].split("・")[-1].strip() != base:
                    raise ValueError("New migration target name mismatch")
                # Council explicitly approved these exact static channel IDs.
                # Prior emoji prefixes and separators must not block renaming.
                log.info("Approved channel rename id=%s old=%r target=%r",cid,channel.name,target)
                if guild.me is None or not channel.permissions_for(guild.me).manage_channels:
                    raise ValueError("Missing manage_channels")
                if cid == 1537889319220551753 and guild.me.guild_permissions.view_audit_log:
                    try:
                        async for entry in guild.audit_logs(limit=100, action=discord.AuditLogAction.channel_update):
                            if getattr(entry.target, "id", None) == cid and getattr(entry.after, "name", None) == channel.name:
                                log.info("Join Novus prior rename audit actor=%s old=%r new=%r at=%s",entry.user_id,getattr(entry.before,"name",None),channel.name,entry.created_at)
                                break
                    except discord.HTTPException:
                        log.warning("Join Novus prior rename audit unavailable")
                await channel.edit(name=target, reason="Council-approved Novus channel naming migration")
                verified = await self.bot.fetch_channel(cid)
                if verified.name != target:
                    raise ValueError("Rename readback mismatch")
                log.info("Approved channel rename verified id=%s name=%s",cid,target)
            except Exception:
                log.exception("Approved channel migration failed id=%s",cid)

async def setup(bot):
    await bot.add_cog(ApprovedChannelMigration(bot))
