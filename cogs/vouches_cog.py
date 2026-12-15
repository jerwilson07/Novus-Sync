"""Trial-member PvM references from full Novus members and staff."""
import asyncio
import datetime
import logging
import os
import re
import sqlite3
from contextlib import closing
from trial_policy import REQUIRED_VOUCHES, RAID_GUIDANCE, PATHWAY_NAMES
from trial_cp_notice import (add_trial_cp_notice,notice_enabled,REVIEW_TITLES,
    PENDING_STATES,set_notice_status,notice_content_key)
from novus_brand_palette import CHAMPAGNE
from novus_artwork import ARTWORK_URLS

import discord
from novus_logging import check, notice
from discord import app_commands
from discord.ext import commands

from novus_roles import ROLE_IDS, MOD_CHAT_ID, STAFF_IDS, GUILD_ID, APPLICATION_CATEGORY_ID
from common import has_non_clan_role, has_novus_member_role


logger = logging.getLogger("WOMBot")

COUNCIL_ROLE_ID = ROLE_IDS["council"]
MODERATOR_ROLE_ID = ROLE_IDS["moderator"]
TRIAL_MOD_ROLE_ID = ROLE_IDS["trial moderator"]
STAFF_ROLE_IDS = (COUNCIL_ROLE_ID, MODERATOR_ROLE_ID, TRIAL_MOD_ROLE_ID)
NOVUS_MOD_CHAT_CHANNEL_ID = MOD_CHAT_ID
DB_FILE = "wom_multi.db"
MAX_VOUCH_COMMENT = 1500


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
        conn.execute("CREATE TABLE IF NOT EXISTS trial_pathway_review_alerts (episode_id INTEGER NOT NULL, pathway TEXT NOT NULL, message_id INTEGER NOT NULL, PRIMARY KEY(episode_id,pathway))")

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
    # Keep the full saved comment; paginate across Discord's 1024-character
    # fields without exceeding the aggregate 6000-character embed limit.
    feedback=formatted_vouches(rows,limit=limit)
    budget=min(4800,max(0,6000-len(embed)-350))
    if len(feedback)>budget:
        suffix="\n… Additional feedback is saved; display limit reached."
        feedback=feedback[:max(0,budget-len(suffix))]+suffix
    chunks=[]
    while feedback:
        if len(feedback)<=1024:
            chunks.append(feedback)
            break
        split=feedback.rfind("\n",0,1025)
        if split<256:split=feedback.rfind(" ",0,1025)
        if split<256:split=1024
        chunks.append(feedback[:split])
        feedback=feedback[split:].lstrip("\n ")
    for i,chunk in enumerate(chunks):
        embed.add_field(name="Member Feedback" if i==0 else "Member Feedback (continued)",value=chunk,inline=False)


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


class ReviewTicketView(discord.ui.View):
    def __init__(self,cog):
        super().__init__(timeout=None)
        self.cog=cog

    @discord.ui.button(label="Open Application Review",style=discord.ButtonStyle.success,custom_id="novus:raidtrial:application:v1")
    async def open_review(self,interaction,button):
        if not interaction.guild or interaction.guild.id!=GUILD_ID or not is_staff(interaction.user):
            return await notice(interaction,False,"Only authorized staff may open application reviews.",ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        try:
            channel=await self.cog.open_review_ticket(interaction.message)
            await notice(interaction,True,f"Application review: {channel.mention}",ephemeral=True)
        except Exception:
            logger.exception("Raid Trial application review failed")
            await notice(interaction,True,"Application review could not be prepared. Check the existing ticket and trial status before retrying.",ephemeral=True)


class VouchesCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._notify_lock = asyncio.Lock()
        self._review_lock = asyncio.Lock()
        self._ivyssa_checked = False
        init_vouch_tables()

    @staticmethod
    def staff_channel(guild: discord.Guild):
        channel_id = os.getenv("NOVUS_VOUCH_STAFF_CHANNEL_ID", "").strip()
        if channel_id.isdecimal():
            channel = guild.get_channel(int(channel_id))
            if (guild.id==GUILD_ID and isinstance(channel,discord.TextChannel)
                    and channel.id==NOVUS_MOD_CHAT_CHANNEL_ID and channel.guild.id==GUILD_ID
                    and not channel.permissions_for(guild.default_role).view_channel):
                return channel
        channel = guild.get_channel(NOVUS_MOD_CHAT_CHANNEL_ID)
        if (guild.id==GUILD_ID and isinstance(channel,discord.TextChannel)
                and channel.id==NOVUS_MOD_CHAT_CHANNEL_ID and channel.guild.id==GUILD_ID
                and not channel.permissions_for(guild.default_role).view_channel):
            return channel
        return None

    async def open_review_ticket(self,message):
        from cogs import application_cog as app
        async with self._review_lock:
            guild=message.guild
            destination=self.staff_channel(guild) if guild else None
            if not guild or guild.id!=GUILD_ID or destination is None or message.author.id!=self.bot.user.id or message.channel.id!=destination.id:
                raise RuntimeError("Invalid staff review source")
            if not message.embeds or message.embeds[0].title not in REVIEW_TITLES:
                raise RuntimeError("Review message mismatch")
            match=re.fullmatch(r"\*\*Trial Member:\*\* <@!?(\d+)>",message.embeds[0].description or "")
            if not match:raise RuntimeError("Review member mismatch")
            member=await guild.fetch_member(int(match[1]))
            cog=self.bot.get_cog("ApplicationCog")
            if not cog:raise RuntimeError("Application service unavailable")
            evidence=await cog.graduation_evidence(guild,member,fresh=True)
            if not app.graduation_ready(evidence):raise RuntimeError("Trial not eligible")
            if notice_enabled():
                probe=discord.Embed()
                if await add_trial_cp_notice(probe,self.bot,guild,member,evidence["episode_id"])!="met":
                    raise RuntimeError("Trial CP requirement not verified")
            footer=message.embeds[0].footer.text or ""
            expected=f"Novus Sync - Trial Review | {evidence['episode_id']} | {evidence['pathway']}"
            if footer!=expected and not (footer=="Novus Sync - Raid Trial" and evidence["pathway"]=="raidtrial"):
                raise RuntimeError("Review pathway or episode changed")
            if not any(r.id==ROLE_IDS["verified"] for r in member.roles):raise RuntimeError("RSN not verified")
            cog=self.bot.get_cog("ApplicationCog")
            category=guild.get_channel(APPLICATION_CATEGORY_ID)
            if not cog or not isinstance(category,discord.CategoryChannel) or category.id!=1560643746188632205:
                raise RuntimeError("Application service/category unavailable")
            from trial_ticket_topic import trial_ticket_identity, trial_ticket_topic
            identity=("application",member.id,evidence["episode_id"])
            marker=trial_ticket_topic(*identity)
            def private(ch):
                if ch.permissions_for(guild.default_role).view_channel:return False
                if not ch.permissions_for(member).view_channel or not ch.permissions_for(member).send_messages:return False
                for role in guild.roles:
                    if role.id not in STAFF_IDS and not role.is_bot_managed() and not role.permissions.administrator and ch.permissions_for(role).view_channel:return False
                for target,ow in ch.overwrites.items():
                    if ow.view_channel is True and not isinstance(target,discord.Role) and target.id not in (member.id,self.bot.user.id):
                        return False
                return True
            # Reuse an unambiguous existing private application before creating a channel.
            channel=None
            for ch in category.text_channels:
                row=app.get_report(ch.id)
                if trial_ticket_identity(ch.topic)==identity or (row and row[0]==member.id and not app.final_approval(ch.id,row[2]) and private(ch)):
                    if not private(ch):raise RuntimeError("Existing review permissions unsafe")
                    if channel and channel.id!=ch.id:raise RuntimeError("Multiple active application tickets")
                    channel=ch
            if channel is None:
                overwrites={guild.default_role:discord.PermissionOverwrite(view_channel=False),
                            member:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,attach_files=True),
                            guild.me:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,manage_channels=True,attach_files=True,embed_links=True)}
                for rid in STAFF_IDS:
                    role=guild.get_role(rid)
                    if role:overwrites[role]=discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,attach_files=True,embed_links=True)
                name=re.sub(r"[^a-z0-9-]","-",member.display_name.casefold()).strip("-") or str(member.id)
                channel=await guild.create_text_channel(f"{name[:70]}-application",category=category,topic=marker,overwrites=overwrites,reason="Completed trial application review")
                channel=await self.bot.fetch_channel(channel.id)
                if not private(channel):raise RuntimeError("New application permissions unsafe")
            if trial_ticket_identity(channel.topic)==identity and channel.topic!=marker:
                await channel.edit(topic=marker,reason="Readable trial ticket topic")
                channel=await guild.fetch_channel(channel.id)
                if channel.topic!=marker or not private(channel):
                    raise RuntimeError("Trial ticket topic readback failed")
            await cog.publish(channel)
            row=app.get_report(channel.id)
            if not row or row[0]!=member.id:raise RuntimeError("Eligibility report not published")
            report=await channel.fetch_message(row[2])
            if report.author.id!=self.bot.user.id or not report.embeds or report.embeds[0].title not in app.REPORT_TITLES:
                raise RuntimeError("Application report identity mismatch")
            # A completed verified Raid Trial graduates through the existing
            # membership approval workflow, without repeating old applications.
            trial=await cog.trial_context(channel,member.id)
            if not app.graduation_ready(trial) or trial.get("episode_id")!=evidence["episode_id"] or trial.get("approval_pathway")!=evidence["approval_pathway"]:raise RuntimeError("Trial graduation eligibility changed")
            report=await channel.fetch_message(row[2])
            await cog.edit_application_report(report,app.report_embed(row[1],None,trial=trial,logo_url=(guild.icon or self.bot.user.display_avatar).url,applicant_id=member.id),content=None,view=app.ApplicationView(cog,row[1],trial=True,graduation=trial["approval_pathway"]))
            if app.get_form_prompt(channel.id):
                await cog.update_form_prompt(channel,"**Trial requirements ready for staff review.**")
            link=discord.ui.View(timeout=None)
            link.add_item(discord.ui.Button(label="View Application Review",url=channel.jump_url))
            await message.edit(view=link)
            logger.info("Raid Trial application review opened member=%s channel=%s report=%s",member.id,channel.id,row[2])
            return channel

    @commands.Cog.listener()
    async def on_ready(self):
        # One-time request: open Ivyssa's existing staff review, never a fuzzy match.
        if self._ivyssa_checked:return
        self._ivyssa_checked=True
        await asyncio.sleep(8)
        guild=self.bot.get_guild(GUILD_ID)
        if not guild:return
        channel=self.staff_channel(guild)
        if not channel:return
        try:
            async for msg in channel.history(limit=150):
                if msg.author.id!=self.bot.user.id or not msg.embeds or msg.embeds[0].title not in REVIEW_TITLES:continue
                match=re.fullmatch(r"\*\*Trial Member:\*\* <@!?(\d+)>",msg.embeds[0].description or "")
                if not match:continue
                member=guild.get_member(int(match[1]))
                if not member or member.display_name.casefold()!="ivyssa":continue
                embed=msg.embeds[0].copy()
                for i,field in enumerate(embed.fields):
                    if field.name=="Application Status" and "/vouches" in field.value:
                        value="\n".join(line for line in field.value.splitlines() if "/vouches" not in line)
                        embed.set_field_at(i,name=field.name,value=value,inline=field.inline)
                        await msg.edit(embed=embed)
                        break
                if any(getattr(b,"url",None) for r in msg.components for b in r.children):return
                await msg.edit(view=ReviewTicketView(self))
                await self.open_review_ticket(msg)
                return
        except Exception:
            logger.exception("Ivyssa application review startup action failed")

    async def notify_pathway_ready(self,guild,member,evidence):
        from cogs.application_cog import graduation_ready
        if not graduation_ready(evidence) or evidence["pathway"] not in ("kc","rpp"):return
        eid,path=evidence["episode_id"],evidence["pathway"]
        async with self._notify_lock:
            channel=self.staff_channel(guild)
            if not isinstance(channel,discord.TextChannel) or channel.id!=MOD_CHAT_ID or guild.id!=GUILD_ID:return
            if channel.permissions_for(guild.default_role).view_channel:return
            if any(channel.permissions_for(role).view_channel for role in guild.roles if role.id not in STAFF_IDS and not role.is_bot_managed() and not role.permissions.administrator):return
            for target,ow in channel.overwrites.items():
                if ow.view_channel is True and not isinstance(target,discord.Role) and (not isinstance(target,discord.Member) or not (target.bot or is_staff(target))):return
            with closing(sqlite3.connect(DB_FILE,timeout=15)) as conn:
                if conn.execute("SELECT 1 FROM trial_pathway_review_alerts WHERE episode_id=? AND pathway=?",(eid,path)).fetchone():return
            footer=f"Novus Sync - Trial Review | {eid} | {path}"
            found=None
            async for msg in channel.history(limit=200):
                if msg.author.id==self.bot.user.id and msg.embeds and msg.embeds[0].title in REVIEW_TITLES and msg.embeds[0].footer.text==footer and msg.embeds[0].description==f"**Trial Member:** {member.mention}":
                    found=msg
                    break
            if not found:
                live=await guild.fetch_member(member.id)
                if not is_trial(live):return
                cog=self.bot.get_cog("ApplicationCog")
                current=await cog.graduation_evidence(guild,live) if cog else None
                if not graduation_ready(current) or current["episode_id"]!=eid or current["pathway"]!=path:return
                embed=discord.Embed(title="Trial Member Ready for Staff Review",description=f"**Trial Member:** {live.mention}",color=discord.Color.green(),timestamp=datetime.datetime.now(datetime.timezone.utc))
                embed.add_field(name="Trial Member Graduation",value=current["summary"],inline=False)
                cp_status=await add_trial_cp_notice(embed,self.bot,guild,live,eid)
                set_notice_status(embed,cp_status)
                embed.set_footer(text=footer)
                found=await channel.send(embed=embed,view=ReviewTicketView(self) if cp_status not in PENDING_STATES else None,allowed_mentions=discord.AllowedMentions.none())
            confirmed=await channel.fetch_message(found.id)
            if confirmed.author.id!=self.bot.user.id or not confirmed.embeds or confirmed.embeds[0].footer.text!=footer:raise RuntimeError("Trial review notification readback mismatch")
            with closing(sqlite3.connect(DB_FILE,timeout=15)) as conn,conn:
                conn.execute("INSERT OR IGNORE INTO trial_pathway_review_alerts VALUES (?,?,?)",(eid,path,found.id))
            logger.info("Trial pathway review notification confirmed episode=%s pathway=%s message=%s",eid,path,found.id)

    async def refresh_completion_notice(self,guild,member,evidence):
        """Edit the same owned staff notice; never repost on CP changes."""
        if not notice_enabled() or not evidence or evidence.get("graduation") is not True:
            return
        eid,path=evidence.get("episode_id"),evidence.get("pathway")
        if type(eid) is not int or path not in ("kc","rpp","raidtrial"):
            return
        async with self._notify_lock:
            channel=self.staff_channel(guild)
            if channel is None or guild.id!=GUILD_ID:
                return
            if any(channel.permissions_for(role).view_channel for role in guild.roles if role.id not in STAFF_IDS and not role.is_bot_managed() and not role.permissions.administrator):
                return
            for target,ow in channel.overwrites.items():
                if ow.view_channel is True and not isinstance(target,discord.Role) and (not isinstance(target,discord.Member) or not (target.bot or is_staff(target))):
                    return
            footer=f"Novus Sync - Trial Review | {eid} | {path}"
            def owned(msg):
                return (msg.author.id==self.bot.user.id and msg.embeds
                    and msg.embeds[0].title in REVIEW_TITLES and msg.embeds[0].footer.text==footer
                    and msg.embeds[0].description==f"**Trial Member:** {member.mention}")
            with closing(sqlite3.connect(DB_FILE,timeout=15)) as conn:
                recorded=conn.execute("SELECT message_id FROM trial_pathway_review_alerts WHERE episode_id=? AND pathway=?",(eid,path)).fetchone()
            if recorded:
                try:
                    msg=await channel.fetch_message(recorded[0])
                except discord.NotFound:
                    return
                if not owned(msg):
                    return
            else:
                msg=None
                async for candidate in channel.history(limit=200):
                    if owned(candidate):
                        msg=candidate
                        break
                if msg is None:
                    return
                with closing(sqlite3.connect(DB_FILE,timeout=15)) as conn,conn:
                    conn.execute("INSERT OR IGNORE INTO trial_pathway_review_alerts VALUES (?,?,?)",(eid,path,msg.id))
            embed=msg.embeds[0].copy()
            cp_status=await add_trial_cp_notice(embed,self.bot,guild,member,eid)
            set_notice_status(embed,cp_status)
            existing_link=any(getattr(b,"url",None) for r in msg.components for b in r.children)
            # Existing review tickets remain accessible; never replace their link.
            has_button=any(getattr(b,"custom_id",None)=="novus:raidtrial:application:v1" for r in msg.components for b in r.children)
            kwargs={}
            if not existing_link and has_button!=(cp_status=="met"):
                kwargs["view"]=ReviewTicketView(self) if cp_status=="met" else None
            if notice_content_key(embed)!=notice_content_key(msg.embeds[0]) or kwargs or msg.content:
                await msg.edit(content=None,embed=embed,allowed_mentions=discord.AllowedMentions.none(),**kwargs)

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
                color=discord.Color.green() if total >= REQUIRED_VOUCHES else discord.Color(0x00A8E1),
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
            cp_status=await add_trial_cp_notice(embed,self.bot,guild,trial,window[0])
            set_notice_status(embed,cp_status)
            embed.set_footer(text=f"Novus Sync - Trial Review | {window[0]} | raidtrial")
            add_vouch_feedback(embed, rows, limit=3)
            try:
                sent=await channel.send(
                    embed=embed,
                    view=ReviewTicketView(self) if cp_status not in PENDING_STATES else None,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.HTTPException:
                logger.exception(
                    "Could not notify staff that trial member %s reached 3 vouches.",
                    trial.id,
                )
                return "send_failed"

            with closing(sqlite3.connect(DB_FILE,timeout=15)) as conn,conn:
                conn.execute("INSERT OR IGNORE INTO trial_pathway_review_alerts VALUES (?,?,?)",(window[0],"raidtrial",sent.id))
            mark_notified(guild.id, trial.id, window)
            return "notified"

    @app_commands.command(
        name="vouch",
        description="Vouch for a Novus trial member after raiding together",
    )
    @app_commands.guild_only()
    @app_commands.describe(
        trial_member="Trial member receiving your vouch",
        comments="Optional notes on PvM skill, mechanics, or teamwork (up to 1,500 characters)",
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
        if len(comments) > MAX_VOUCH_COMMENT:
            await notice(interaction, False, 
                f"Comments must be {MAX_VOUCH_COMMENT:,} characters or fewer.", ephemeral=True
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
            else discord.Color(0x00A8E1),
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
    cog=VouchesCog(bot)
    await bot.add_cog(cog)
    bot.add_view(ReviewTicketView(cog))
