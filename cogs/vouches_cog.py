"""Trial-member PvM references from full Novus members and staff."""
import asyncio
import datetime
import logging
import os
import sqlite3
from contextlib import closing
from trial_policy import REQUIRED_VOUCHES, RAID_GUIDANCE, STAFF_RAID_GUIDANCE

import discord
from novus_logging import check, notice
from discord import app_commands
from discord.ext import commands

from novus_roles import ROLE_IDS, MOD_CHAT_ID, STAFF_IDS
from common import has_non_clan_role, has_novus_member_role


logger = logging.getLogger("WOMBot")

COUNCIL_ROLE_ID = ROLE_IDS["council"]
MODERATOR_ROLE_ID = ROLE_IDS["moderator"]
TRIAL_MOD_ROLE_ID = ROLE_IDS["trial moderator"]
STAFF_ROLE_IDS = (COUNCIL_ROLE_ID, MODERATOR_ROLE_ID, TRIAL_MOD_ROLE_ID)
NOVUS_MOD_CHAT_CHANNEL_ID = MOD_CHAT_ID
DB_FILE = "wom_multi.db"


def is_staff(member: discord.Member) -> bool:
    return any(role.id in STAFF_IDS for role in getattr(member, "roles", ()))


def is_trial(member: discord.Member) -> bool:
    return (
        not member.bot
        and any(role.id == ROLE_IDS["trial member"] for role in member.roles)
    )


def is_eligible_voucher(member: discord.Member) -> bool:
    # Clan Friends, unverified visitors, and trial members cannot vouch. Full members
    # and staff submit under their own Discord account.
    return (
        not member.bot
        and not has_non_clan_role(member)
        and not is_trial(member)
        and (has_novus_member_role(member) or is_staff(member))
    )


def init_vouch_tables():
    """Preserve historical rows; allow the same voucher on a later trial."""
    with closing(sqlite3.connect(DB_FILE,timeout=15)) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""CREATE TABLE IF NOT EXISTS trial_vouches (
            guild_id INTEGER NOT NULL, trial_member_id INTEGER NOT NULL,
            voucher_id INTEGER NOT NULL, submitted_by_id INTEGER NOT NULL,
            comment TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
            episode_id INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(guild_id,trial_member_id,voucher_id,episode_id))""")
        if "episode_id" not in {r[1] for r in conn.execute("PRAGMA table_info(trial_vouches)")}:
            conn.execute("ALTER TABLE trial_vouches RENAME TO trial_vouches_legacy_migration")
            conn.execute("""CREATE TABLE trial_vouches (
                guild_id INTEGER NOT NULL, trial_member_id INTEGER NOT NULL,
                voucher_id INTEGER NOT NULL, submitted_by_id INTEGER NOT NULL,
                comment TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
                episode_id INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(guild_id,trial_member_id,voucher_id,episode_id))""")
            conn.execute("""INSERT INTO trial_vouches
                SELECT guild_id,trial_member_id,voucher_id,submitted_by_id,comment,created_at,0
                FROM trial_vouches_legacy_migration""")
            conn.execute("DROP TABLE trial_vouches_legacy_migration")
        conn.execute("""CREATE TABLE IF NOT EXISTS trial_vouch_notifications (
            guild_id INTEGER NOT NULL, trial_member_id INTEGER NOT NULL, notified_at TEXT NOT NULL,
            PRIMARY KEY(guild_id,trial_member_id))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS trial_vouch_episode_notifications (
            guild_id INTEGER NOT NULL, trial_member_id INTEGER NOT NULL, episode_id INTEGER NOT NULL,
            notified_at TEXT NOT NULL, PRIMARY KEY(guild_id,trial_member_id,episode_id))""")

def parse_stamp(value):
    try:
        stamp=datetime.datetime.fromisoformat(value.replace("Z","+00:00"))
        return stamp if stamp.tzinfo else stamp.replace(tzinfo=datetime.timezone.utc)
    except (ValueError,TypeError,AttributeError):
        return None

def _window_rows(conn,guild_id,trial_id,window,now=None):
    eid,start,deadline=window
    end=min(deadline,now or datetime.datetime.now(datetime.timezone.utc))
    rows=conn.execute("""SELECT voucher_id,submitted_by_id,comment,created_at
        FROM trial_vouches WHERE guild_id=? AND trial_member_id=? AND episode_id IN (0,?)
        ORDER BY created_at,voucher_id""",(guild_id,trial_id,eid)).fetchall()
    unique={}
    for row in rows:
        stamp=parse_stamp(row[3])
        if stamp and start<=stamp<=end:
            unique.setdefault(row[0],row)
    return list(unique.values())

def get_vouches(guild_id,trial_id,window=None,now=None):
    """Unscoped reads are historical only; live decisions pass a verified window."""
    with closing(sqlite3.connect(DB_FILE,timeout=15)) as conn:
        if window:
            return _window_rows(conn,guild_id,trial_id,window,now)
        return conn.execute("""SELECT voucher_id,submitted_by_id,comment,created_at
            FROM trial_vouches WHERE guild_id=? AND trial_member_id=?
            ORDER BY created_at,voucher_id""",(guild_id,trial_id)).fetchall()

async def active_vouch_window(bot,guild,member):
    if not is_trial(member):
        return None
    tc=bot.get_cog("TrialKCEligibilityCog")
    if not tc:
        return None
    from cogs.trial_kc_eligibility_cog import episode
    before=episode(member.id)
    if not before:
        return None
    pathway,start,deadline=await tc.trial_timing(guild,member)
    after=episode(member.id)
    if (pathway!="raidtrial" or not start or not deadline or not after
            or after["episode_id"]!=before["episode_id"]):
        return None
    return after["episode_id"],start,deadline

def record_vouch(guild_id,trial_id,voucher_id,submitter_id,comment,window,now=None):
    eid,start,deadline=window
    now=now or datetime.datetime.now(datetime.timezone.utc)
    if not start<=now<=deadline:
        return False
    with closing(sqlite3.connect(DB_FILE,timeout=15)) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        active=conn.execute("""SELECT 1 FROM trial_analytics_episodes
            WHERE episode_id=? AND guild_id=? AND discord_id=? AND ended_at IS NULL""",
            (eid,guild_id,trial_id)).fetchone()
        if not active or any(row[0]==voucher_id for row in _window_rows(conn,guild_id,trial_id,window,now)):
            return False
        try:
            conn.execute("""INSERT INTO trial_vouches
                (guild_id,trial_member_id,voucher_id,submitted_by_id,comment,created_at,episode_id)
                VALUES (?,?,?,?,?,?,?)""",(guild_id,trial_id,voucher_id,submitter_id,comment,now.isoformat(),eid))
        except sqlite3.IntegrityError:
            return False
        return True

def has_been_notified(guild_id,trial_id,window):
    eid,start,deadline=window
    with closing(sqlite3.connect(DB_FILE,timeout=15)) as conn:
        if conn.execute("""SELECT 1 FROM trial_vouch_episode_notifications
            WHERE guild_id=? AND trial_member_id=? AND episode_id=?""",(guild_id,trial_id,eid)).fetchone():
            return True
        legacy=conn.execute("""SELECT notified_at FROM trial_vouch_notifications
            WHERE guild_id=? AND trial_member_id=?""",(guild_id,trial_id)).fetchone()
        stamp=parse_stamp(legacy[0]) if legacy else None
        return bool(stamp and start<=stamp<=deadline)

def mark_notified(guild_id,trial_id,window):
    with closing(sqlite3.connect(DB_FILE,timeout=15)) as conn,conn:
        conn.execute("INSERT OR IGNORE INTO trial_vouch_episode_notifications VALUES (?,?,?,?)",
            (guild_id,trial_id,window[0],datetime.datetime.now(datetime.timezone.utc).isoformat()))


def formatted_vouches(rows: list[tuple], limit: int = 10) -> str:
    lines = []
    for i, (voucher_id, _submitted_by, comment, _created) in enumerate(
        rows[:limit], start=1
    ):
        line = f"**{i}.** <@{voucher_id}>"
        if comment:
            line += f" — {discord.utils.escape_mentions(comment)}"
        lines.append(line)
    if len(rows) > limit:
        lines.append(f"…and {len(rows) - limit} more.")
    return "\n".join(lines) or "No vouches recorded yet."


def add_vouch_feedback(embed, rows, limit=10):
    # Preserve the existing review's 3900-character allowance while keeping
    # individual Discord fields below their 1024-character limit.
    feedback = formatted_vouches(rows, limit=limit)[:3900]
    chunks = []
    current = ""
    for line in feedback.splitlines():
        if len(current) + len(line) + 1 > 1024 and current:
            chunks.append(current)
            current = ""
        current = (current + "\n" if current else "") + line
    if current:
        chunks.append(current)
    for i, chunk in enumerate(chunks):
        embed.add_field(name="Member Feedback" if i == 0 else "Member Feedback (continued)", value=chunk, inline=False)


async def trial_member_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    """Suggest only current Trial Member role holders in the guild."""
    guild = interaction.guild
    if guild is None or not is_staff(interaction.user):
        return []

    search = current.strip().casefold()
    members = sorted(
        (member for member in guild.members if is_trial(member)),
        key=lambda member: (member.display_name.casefold(), member.id),
    )
    choices = []
    for member in members:
        searchable = (member.display_name, member.name, member.global_name or "", str(member.id))
        if search and not any(search in value.casefold() for value in searchable):
            continue
        label = f"{member.display_name} (@{member.name})"
        choices.append(
            app_commands.Choice(name=label[:100], value=str(member.id))
        )
        if len(choices) == 25:
            break
    return choices


class VouchesCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._notify_lock = asyncio.Lock()
        init_vouch_tables()

    @staticmethod
    def staff_channel(guild: discord.Guild):
        channel_id = os.getenv("NOVUS_VOUCH_STAFF_CHANNEL_ID", "").strip()
        if channel_id.isdecimal():
            channel = guild.get_channel(int(channel_id))
            if isinstance(channel, discord.TextChannel):
                return channel
        return guild.get_channel(NOVUS_MOD_CHAT_CHANNEL_ID) or discord.utils.get(
            guild.text_channels, name="mod-chat"
        )

    async def notify_new_vouch(
        self, guild: discord.Guild, trial: discord.Member,
        voucher: discord.Member, total: int
    ) -> bool:
        """Quiet staff-side activity note; no role or member pings."""
        channel = self.staff_channel(guild)
        if channel is None:
            logger.warning(
                "Could not post new trial vouch for %s: #mod-chat unavailable.",
                trial.id,
            )
            return False
        try:
            embed = discord.Embed(
                title="New Trial Vouch",
                color=discord.Color.green() if total >= REQUIRED_VOUCHES else discord.Color.blurple(),
                timestamp=datetime.datetime.now(datetime.timezone.utc),
            )
            embed.add_field(name="Trial Member", value=trial.mention, inline=False)
            embed.add_field(name="Vouched by", value=voucher.mention, inline=False)
            embed.add_field(name="Vouch Progress", value=f"**{total}/{REQUIRED_VOUCHES}** unique vouches", inline=False)
            embed.set_footer(text="Novus Sync - Raid Trial")
            embed.set_thumbnail(url=(guild.icon or self.bot.user.display_avatar).url)
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            logger.exception(
                "Could not post new trial vouch for %s from %s.",
                trial.id, voucher.id,
            )
            return False
        return True

    async def notify_if_ready(self, guild: discord.Guild, trial: discord.Member, window) -> str:
        """Send exactly one staff review alert once 3 distinct vouches exist."""
        async with self._notify_lock:
            rows = get_vouches(guild.id, trial.id, window)
            if len(rows) < REQUIRED_VOUCHES or has_been_notified(guild.id, trial.id, window):
                return "already_notified" if len(rows) >= REQUIRED_VOUCHES else "pending"

            channel = self.staff_channel(guild)
            if channel is None:
                logger.warning(
                    "Trial vouch threshold reached for %s in guild %s, "
                    "but #mod-chat / NOVUS_VOUCH_STAFF_CHANNEL_ID was not found.",
                    trial.id, guild.id,
                )
                return "missing_channel"

            embed = discord.Embed(
                title="Trial Member Ready for Staff Review",
                description=f"**Trial Member:** {trial.mention}",
                color=discord.Color.green(),
                timestamp=datetime.datetime.now(datetime.timezone.utc),
            )
            embed.add_field(name="Vouch Progress", value=f"{check()} **{len(rows)}/{REQUIRED_VOUCHES}** unique vouches", inline=False)
            embed.add_field(name="Application Status", value=f"Vouch requirement met • Staff approval pending\n{STAFF_RAID_GUIDANCE}", inline=False)
            embed.set_footer(text="Novus Sync - Raid Trial")
            embed.set_thumbnail(url=(guild.icon or self.bot.user.display_avatar).url)
            embed.add_field(
                name="Member Feedback",
                value=formatted_vouches(rows, limit=3)[:1024],
                inline=False,
            )
            roles = " ".join(f"<@&{role_id}>" for role_id in STAFF_ROLE_IDS)
            try:
                await channel.send(
                    content=roles,
                    embed=embed,
                    allowed_mentions=discord.AllowedMentions(
                        everyone=False, users=False, roles=True
                    ),
                )
            except discord.HTTPException:
                logger.exception(
                    "Could not notify staff that trial member %s reached 3 vouches.",
                    trial.id,
                )
                return "send_failed"

            mark_notified(guild.id, trial.id, window)
            return "notified"

    @app_commands.command(
        name="vouch",
        description="Vouch for a Novus trial member after raiding together",
    )
    @app_commands.guild_only()
    @app_commands.describe(
        trial_member="Trial member receiving your vouch",
        comments="Optional notes on PvM skill, mechanics, or teamwork",
    )
    async def vouch(
        self,
        interaction: discord.Interaction,
        trial_member: discord.Member,
        comments: str = "",
    ):
        if not is_eligible_voucher(interaction.user):
            await notice(interaction, False, 
                "Only full Novus Members and staff can submit vouches.",
                ephemeral=True,
            )
            return
        if not is_trial(trial_member):
            await notice(interaction, False, 
                "The first selection must have the Trial Member role.",
                ephemeral=True,
            )
            return
        if trial_member.id == interaction.user.id:
            await notice(interaction, False, 
                "You cannot vouch for yourself.", ephemeral=True
            )
            return
        comments = comments.strip()
        if len(comments) > 500:
            await notice(interaction, False, 
                "Comments must be 500 characters or fewer.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        window=await active_vouch_window(self.bot,interaction.guild,trial_member)
        if not window or datetime.datetime.now(datetime.timezone.utc)>window[2]:
            await notice(interaction,True,"No verified, open Raid Trial. Contact staff for classification or extension.",ephemeral=True)
            return
        inserted = record_vouch(
            interaction.guild_id, trial_member.id, interaction.user.id,
            interaction.user.id, comments, window,
        )
        rows = get_vouches(interaction.guild_id, trial_member.id, window)
        if not inserted:
            await notice(interaction, True, 
                f"You have already vouched for {trial_member.mention}. "
                "One vouch per member per active Raid Trial.",
                ephemeral=True,
            )
            return

        from trial_lifecycle import mark_dirty
        mark_dirty()
        # The threshold review already includes the final vouch.
        activity_posted = True
        if len(rows) < REQUIRED_VOUCHES:
            activity_posted = await self.notify_new_vouch(
                interaction.guild, trial_member, interaction.user, len(rows)
            )
        status = await self.notify_if_ready(interaction.guild, trial_member, window)
        message = (
            f"Recorded your vouch for {trial_member.mention}.\n"
            f"**Progress: {len(rows)}/{REQUIRED_VOUCHES} unique vouches**"
        )
        if not activity_posted:
            message += "\nThe staff activity notification could not be sent; your vouch is still saved."
        if status == "notified":
            message += "\nStaff have been notified in the review channel."
        elif status in {"missing_channel", "send_failed"}:
            message += (
                "\n**Staff alert not sent.** Please check #mod-chat or configure "
                "`NOVUS_VOUCH_STAFF_CHANNEL_ID` and notify staff manually."
            )
        elif len(rows) >= REQUIRED_VOUCHES:
            message += "\nThe 3-vouch staff notification was already sent."
        await notice(interaction, True, message, ephemeral=True)

    @app_commands.command(
        name="vouches",
        description="Review a trial member's recorded vouches and comments",
    )
    @app_commands.guild_only()
    @app_commands.describe(trial_member="Select a member with the Trial Member role")
    @app_commands.autocomplete(trial_member=trial_member_autocomplete)
    async def vouches(
        self, interaction: discord.Interaction, trial_member: str
    ):
        if not is_staff(interaction.user):
            await notice(interaction, False, 
                "Only Trial Moderators, Moderators, and Council may view vouches.",
                ephemeral=True,
            )
            return

        # Autocomplete values are Discord IDs, not mutable display names.
        # Validate again on execution since an API user can submit arbitrary text.
        if not trial_member.isdecimal():
            await notice(interaction, False, 
                "Please select a trial member from the suggestions.",
                ephemeral=True,
            )
            return
        member = interaction.guild.get_member(int(trial_member))
        if member is None:
            try:
                member = await interaction.guild.fetch_member(int(trial_member))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                member = None
        if member is None or not is_trial(member):
            await notice(interaction, False, 
                "This person is not a current Trial Member. Select a trial member from the suggestions.",
                ephemeral=True,
            )
            return

        window=await active_vouch_window(self.bot,interaction.guild,member)
        if not window:
            await notice(interaction,False,"No verified active Raid Trial. Check the assigned pathway and deadline.",ephemeral=True)
            return
        rows = get_vouches(interaction.guild_id, member.id, window)
        embed = discord.Embed(
            title="✦ Novus Trial Vouches",
            description=f"**Trial Member:** {member.mention}",
            color=discord.Color.green() if len(rows) >= REQUIRED_VOUCHES
            else discord.Color.blurple(),
        )
        embed.add_field(
            name="Vouch Progress",
            value=f"{check() if len(rows) >= REQUIRED_VOUCHES else '▫️'} **{len(rows)}/{REQUIRED_VOUCHES}** unique vouches\n\u200b",
            inline=False,
        )
        add_vouch_feedback(embed, rows)
        embed.set_footer(text="Novus Sync - Raid Trial")
        embed.add_field(name="Trial Deadline",value=f"<t:{int(window[2].timestamp())}:D>",inline=False)
        embed.set_thumbnail(url=(interaction.guild.icon or self.bot.user.display_avatar).url)
        if len(rows) >= REQUIRED_VOUCHES:
            embed.add_field(
                name="Staff Notification",
                value="Sent" if has_been_notified(interaction.guild_id, member.id, window)
                else "Pending — check the staff notification channel",
                inline=False,
            )
        await notice(interaction, False, embed=embed, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(VouchesCog(bot))
