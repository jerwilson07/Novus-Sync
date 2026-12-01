"""Initialize new private MEE6 tickets without replacing their existing controls."""
import asyncio
import datetime as dt
import logging
import re
import unicodedata
from contextlib import closing

import discord
from discord.ext import commands, tasks

from cogs.ticket_access_cog import GUILD_ID, reminder_db

logger = logging.getLogger("WOMBot")
MISC = 1532957347507601419
LEARN = 1560642906518331402
RAID_ELDER = 1560644228420341770
CATEGORY_SUFFIXES = {
    1560643746188632205: "application",
    RAID_ELDER: "raid-elder",
    1560643971623944203: "pvm-diary",
}
NAMING_CATEGORIES = frozenset((MISC, LEARN, *CATEGORY_SUFFIXES))
FOOTER = "Novus Sync | Ticket Introduction"
INTROS = {
    "become staff": ("staff", "Staff Application", 0x5865F2,
        "Thank you for your interest in joining the Novus staff team.\n\n"
        "• Which staff position are you interested in?\n"
        "• Why would you like to join the team?\n"
        "• What experience or skills would you bring?"),
    "suggestions": ("suggestions", "Suggestions", 0x5865F2,
        "We're always looking for ways to improve Novus.\n\n"
        "• What is your suggestion?\n"
        "• How would it benefit the community?"),
    "support": ("support", "Support", 0x55C9E9,
        "How can we assist you?\n\n"
        "• Describe the issue you're experiencing.\n"
        "• Include relevant screenshots or details.\n\n"
        "-# Never share passwords or account credentials."),
    "donation": ("donation", "Donation", 0x248046,
        "Thank you for supporting Novus!\n\n"
        "Let us know what you would like to contribute.\n\n"
        "-# Please wait for staff guidance before making a contribution."),
    "report": ("report", "Report", 0xDA373C,
        "Please provide the following for staff review.\n\n"
        "• Member(s) involved\n"
        "• Description of the incident\n"
        "• Relevant screenshots or proof"),
}
RAID_ELDER_INTRO = (
    "raid-elder", "Raid Elder Application", 0xDA373C,
    "Thank you for applying to become a **Raid Elder**.\n\n"
    "Your application will be reviewed by staff. If selected to move forward, we’ll coordinate one or more **trial teaching runs**.\n\n"
    "Trial runs will be **spectated and evaluated** based on raid knowledge, current strategies, communication, and overall teaching ability.\n\n"
    "We’ll follow up with next steps once your application has been reviewed.",
)


def introduction_for(category, label):
    if category == MISC:
        return INTROS.get(label)
    if category == RAID_ELDER:
        return RAID_ELDER_INTRO
    return None


LEARNERS = {
    "hmt": "hmt", "hard mode theatre of blood": "hmt",
    "theatre of blood hard mode": "hmt", "hard mode tob": "hmt", "tob hard mode": "hmt",
    "tfa": "tfa", "the fractured archive": "tfa",
    "cmcox": "cmcox", "cm cox": "cmcox", "cox cm": "cmcox",
    "challenge mode chambers of xeric": "cmcox", "chambers of xeric challenge mode": "cmcox",
    "chambers of xeric": "cox", "cox": "cox",
    "theatre of blood": "tob", "tob": "tob",
    "tombs of amascut": "toa", "toa": "toa",
    "expert toa": "toa-expert", "toa expert": "toa-expert",
}


def metadata(topic):
    match = re.fullmatch(r"Ticket #(\d+)\s+-\s+Type:\s*(.+?)\s+-\s+Created by:\s*<@!?(\d+)>\s*", topic or "", re.I)
    if not match:
        return None
    label = re.sub(r"<a?:[A-Za-z0-9_]+:\d+>", "", match.group(2))
    label = re.sub(r"^[^A-Za-z0-9]+", "", label.strip()).casefold()
    label = re.sub(r"[^a-z0-9]+", " ", label).strip()
    return match.group(1), label, int(match.group(3))


def slug(value):
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().casefold()
    return re.sub(r"[^a-z0-9]+", "-", value).strip("-")


def ticket_name(number, member, suffix):
    name = slug(member.display_name) or slug(member.name) or str(member.id)
    name = name[:max(1, 100-len(number)-len(suffix)-2)].rstrip("-")
    return f"{number}-{name}-{suffix}"


def suffix_for(category, label):
    if category == MISC:
        return INTROS[label][0] if label in INTROS else None
    if category == LEARN:
        return LEARNERS.get(label)
    return CATEGORY_SUFFIXES.get(category)


def opening(message):
    if not message.author.bot:
        return False
    labels = {str(getattr(item, "label", "")).casefold().strip()
              for row in message.components for item in getattr(row, "children", ())}
    return {"close", "delete"}.issubset(labels)


class TicketIntroductionCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()
        with closing(reminder_db()) as conn, conn:
            conn.execute("CREATE TABLE IF NOT EXISTS ticket_intro_config (id INTEGER PRIMARY KEY CHECK(id=1), enabled_at TEXT NOT NULL)")
            conn.execute("INSERT OR IGNORE INTO ticket_intro_config VALUES (1,?)", (dt.datetime.now(dt.timezone.utc).isoformat(),))
            self.enabled_at = dt.datetime.fromisoformat(conn.execute("SELECT enabled_at FROM ticket_intro_config WHERE id=1").fetchone()[0])
            conn.execute("CREATE TABLE IF NOT EXISTS ticket_intro_category_config (category_id INTEGER PRIMARY KEY, enabled_at TEXT NOT NULL)")
            conn.execute("INSERT OR IGNORE INTO ticket_intro_category_config VALUES (?,?)", (RAID_ELDER, dt.datetime.now(dt.timezone.utc).isoformat()))
            self.raid_elder_enabled_at = dt.datetime.fromisoformat(conn.execute("SELECT enabled_at FROM ticket_intro_category_config WHERE category_id=?", (RAID_ELDER,)).fetchone()[0])
            conn.execute("CREATE TABLE IF NOT EXISTS ticket_intro_delivery (channel_id INTEGER PRIMARY KEY, intro_id INTEGER, renamed INTEGER NOT NULL DEFAULT 0)")
        self.recover.start()

    def cog_unload(self):
        self.recover.cancel()

    def eligible(self, channel):
        return (isinstance(channel, discord.TextChannel) and channel.guild.id == GUILD_ID
                and channel.category_id in NAMING_CATEGORIES
                and not channel.permissions_for(channel.guild.default_role).view_channel)

    def intro_due(self, channel):
        if channel.category_id == MISC:
            return channel.created_at >= self.enabled_at
        if channel.category_id == RAID_ELDER:
            return channel.created_at >= self.raid_elder_enabled_at
        return False

    async def process(self, channel):
        if not self.eligible(channel):
            return
        async with self.lock:
            with closing(reminder_db()) as conn:
                row = conn.execute("SELECT intro_id,renamed FROM ticket_intro_delivery WHERE channel_id=?", (channel.id,)).fetchone()
            intro_due = self.intro_due(channel)
            if row and row[1] and (not intro_due or row[0]):
                return
            channel = await channel.guild.fetch_channel(channel.id)
            if not self.eligible(channel):
                return
            intro_due = self.intro_due(channel)
            data = metadata(channel.topic)
            if not data:
                return
            number, label, creator = data
            suffix = suffix_for(channel.category_id, label)
            if not suffix:
                return
            member = channel.guild.get_member(creator) or await channel.guild.fetch_member(creator)
            perms = channel.permissions_for(member)
            if member.bot or not (perms.view_channel and perms.send_messages):
                return
            me = channel.guild.me
            bot_perms = channel.permissions_for(me)
            if not (bot_perms.view_channel and bot_perms.read_message_history and bot_perms.send_messages):
                return
            messages = [m async for m in channel.history(limit=30, oldest_first=True)]
            original = next((m for m in messages if opening(m)
                and m.created_at-channel.created_at <= dt.timedelta(minutes=10)), None)
            if original is None:
                return
            if not intro_due and channel.created_at < self.enabled_at:
                # Backfill names only for open tickets, not closed/archived conversations.
                close_buttons = [item for row in original.components for item in getattr(row, "children", ())
                    if str(getattr(item, "label", "")).strip().casefold() == "close"]
                if not any(not getattr(item, "disabled", True) for item in close_buttons):
                    return
            intro_id = row[0] if row else None
            renamed = bool(row and row[1])
            if intro_due and not intro_id:
                previous = next((m for m in messages if m.author.id == self.bot.user.id
                    and any(e.footer.text == FOOTER for e in m.embeds)), None)
                if not previous:
                    intro = introduction_for(channel.category_id, label)
                    if intro is None:
                        return
                    _, title, color, description = intro
                    embed = discord.Embed(title=f"NOVUS | {title}", color=color, description=description)
                    embed.set_footer(text=FOOTER)
                    previous = await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                intro_id = previous.id
                with closing(reminder_db()) as conn, conn:
                    conn.execute("INSERT INTO ticket_intro_delivery VALUES (?,?,?) ON CONFLICT(channel_id) DO UPDATE SET intro_id=excluded.intro_id",
                                 (channel.id, intro_id, int(renamed)))
                logger.info("Ticket introduction delivered channel=%s type=%s message=%s", channel.id, label, intro_id)
            if not renamed and bot_perms.manage_channels:
                desired = ticket_name(number, member, suffix)
                if channel.name != desired:
                    updated = await channel.edit(name=desired, reason="Novus ticket naming")
                    if updated.name != desired:
                        return
                with closing(reminder_db()) as conn, conn:
                    conn.execute("INSERT INTO ticket_intro_delivery VALUES (?,?,1) ON CONFLICT(channel_id) DO UPDATE SET renamed=1", (channel.id, intro_id))
                logger.info("Novus ticket name verified channel=%s name=%s", channel.id, desired)

    async def safe_process(self, channel):
        try:
            await self.process(channel)
        except discord.NotFound:
            pass
        except Exception:
            logger.exception("Ticket initialization failed channel=%s", channel.id)

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel):
        if self.eligible(channel):
            await self.safe_process(channel)

    @commands.Cog.listener()
    async def on_guild_channel_update(self, before, after):
        if (isinstance(before, discord.TextChannel) and isinstance(after, discord.TextChannel)
                and (before.topic != after.topic or before.category_id != after.category_id)):
            if self.eligible(after):
                await self.safe_process(after)

    @commands.Cog.listener()
    async def on_message(self, message):
        if self.eligible(message.channel) and opening(message):
            await self.safe_process(message.channel)

    @tasks.loop(minutes=2)
    async def recover(self):
        guild = self.bot.get_guild(GUILD_ID)
        if guild:
            for channel in guild.text_channels:
                if self.eligible(channel):
                    await self.safe_process(channel)

    @recover.before_loop
    async def before_recover(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(TicketIntroductionCog(bot))
