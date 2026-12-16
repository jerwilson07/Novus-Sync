"""Staff-only warning and strike intake; never executes disciplinary sanctions."""
import asyncio
from contextlib import closing
import logging
import os
from pathlib import Path
import sqlite3

import discord
from discord import app_commands
from discord.ext import commands, tasks

from novus_artwork import novus_icon_url
from novus_brand_palette import CHAMPAGNE, DIARY_RED
from novus_channels import GUILD_ID, MOD_CHAT_ID
from novus_roles import STAFF_IDS, ROLE_IDS

log = logging.getLogger("WOMBot")
NONE = discord.AllowedMentions.none()
THRESHOLD = 3
ARCHIVE_STAFF_IDS = frozenset(ROLE_IDS[name] for name in ('moderator','council','founder'))
RECOMMENDATION = (
    "Disciplinary review recommended: consider temporary suspension, clan removal "
    "or a server ban based on the severity, circumstances and prior history of the "
    "offences. Final action is at staff discretion; no sanction is automatic."
)
DATA_DIR = Path(os.getenv("NOVUS_DATA_DIR") or Path(__file__).resolve().parents[1])


class ReviewStore:
    def __init__(self, path):
        self.path = path
        with closing(self.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS member_reviews (
                case_id INTEGER PRIMARY KEY, member_id INTEGER NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('Warning','Strike')),
                staff_id INTEGER NOT NULL, thread_id INTEGER NOT NULL UNIQUE,
                strike_count INTEGER NOT NULL, alert_id INTEGER,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    def get(self, case_id):
        with closing(self.connect()) as db:
            return db.execute("SELECT * FROM member_reviews WHERE case_id=?", (case_id,)).fetchone()

    def strikes(self, member_id):
        with closing(self.connect()) as db:
            return db.execute("SELECT COUNT(*) FROM member_reviews WHERE member_id=? AND kind='Strike'", (member_id,)).fetchone()[0]

    def record(self, case_id, member_id, kind, staff_id, thread_id):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT * FROM member_reviews WHERE case_id=?", (case_id,)).fetchone()
            if prior:
                return prior
            count = db.execute("SELECT COUNT(*) FROM member_reviews WHERE member_id=? AND kind='Strike'", (member_id,)).fetchone()[0]
            count += int(kind == "Strike")
            db.execute("INSERT INTO member_reviews(case_id,member_id,kind,staff_id,thread_id,strike_count) VALUES (?,?,?,?,?,?)",
                       (case_id,member_id,kind,staff_id,thread_id,count))
            return db.execute("SELECT * FROM member_reviews WHERE case_id=?", (case_id,)).fetchone()

    def pending(self):
        with closing(self.connect()) as db:
            return db.execute("SELECT * FROM member_reviews WHERE alert_id IS NULL ORDER BY case_id").fetchall()

    def notified(self, case_id, alert_id):
        with closing(self.connect()) as db, db:
            db.execute("UPDATE member_reviews SET alert_id=? WHERE case_id=?", (alert_id,case_id))


def staff_allowed(interaction):
    return (interaction.guild_id == GUILD_ID
            and isinstance(interaction.user, discord.Member)
            and any(r.id in STAFF_IDS for r in interaction.user.roles))


def private_destination(guild, destination, expected_type):
    if not isinstance(destination, expected_type) or guild.me is None:
        return False
    if destination.permissions_for(guild.default_role).view_channel:
        return False
    for role in guild.roles:
        if role.id not in STAFF_IDS and not role.is_bot_managed() and destination.permissions_for(role).view_channel:
            return False
    for target, overwrite in destination.overwrites.items():
        if (isinstance(target, discord.Member) and overwrite.view_channel is True
                and not target.bot and not any(r.id in STAFF_IDS for r in target.roles)):
            return False
    perms = destination.permissions_for(guild.me)
    return perms.view_channel and perms.send_messages and perms.embed_links and perms.read_message_history


def archive_staff(member):
    return any(r.id in ARCHIVE_STAFF_IDS for r in member.roles)


def archive_permissions_safe(chat, members):
    for member in members:
        if member.bot:
            continue
        perms = chat.permissions_for(member)
        if archive_staff(member):
            if not (perms.view_channel and perms.manage_threads and perms.read_message_history):
                return False
        elif perms.view_channel and (perms.manage_threads or perms.administrator):
            return False
    return True


async def archive_destination(guild):
    chat = guild.get_channel(MOD_CHAT_ID)
    if not private_destination(guild, chat, discord.TextChannel):
        return None
    trial = guild.get_role(ROLE_IDS["trial moderator"])
    mod = guild.get_role(ROLE_IDS["moderator"])
    if trial is None or mod is None:
        return None
    bot_perms = chat.permissions_for(guild.me)
    if not (bot_perms.create_private_threads and bot_perms.manage_threads and
            bot_perms.send_messages_in_threads and bot_perms.manage_roles):
        return None
    # Restrict only this channel; preserve all other overwrite bits.
    # Never add individual members to archive threads: access follows current staff roles.
    for role, allowed in ((trial, False), (mod, True)):
        overwrite = chat.overwrites_for(role)
        if overwrite.manage_threads is not allowed:
            overwrite.manage_threads = allowed
            await chat.set_permissions(role,overwrite=overwrite,
                                       reason="Novus private disciplinary archives: moderator and above")
    # Check combined roles/member-specific overrides, not merely the Trial Moderator role.
    # Fetch a complete membership list when the cache is not complete; fail closed on error.
    members = guild.members if guild.chunked else [m async for m in guild.fetch_members(limit=None)]
    if not archive_permissions_safe(chat,members):
        log.warning("Member review archive withheld: effective mod-chat permissions are unsafe")
        return None
    return chat


def primary_rsn(member):
    try:
        with closing(sqlite3.connect("wom_multi.db", timeout=5)) as db:
            row = db.execute("SELECT rsn FROM links WHERE guild_id=? AND discord_id=?", (member.guild.id,member.id)).fetchone()
        if row and row[0]:
            return str(row[0])
    except sqlite3.Error:
        log.warning("Member review primary RSN unavailable for %s", member.id)
    return "Unlinked / verify manually"


def plain(value):
    return discord.utils.escape_markdown(discord.utils.escape_mentions(str(value).strip()))


def disciplinary(kind, count):
    return kind == "Strike" and count >= THRESHOLD


def case_embed(guild, member, staff, kind, fields, case_id, count):
    e = discord.Embed(title=f"NOVUS | {kind}",
                      color=DIARY_RED if disciplinary(kind,count) else CHAMPAGNE,
                      timestamp=discord.utils.utcnow())
    e.set_author(name="Member Review", icon_url=novus_icon_url(guild))
    e.add_field(name="Subject",value=f"{member.mention} · {plain(member)}\nDiscord ID: `{member.id}`\nPrimary RSN: **{plain(primary_rsn(member))}**",inline=False)
    for label, value in fields:
        if label == "Incident description":
            e.description = f"**Incident description**\n{value}"
        else:
            e.add_field(name=label,value=value or "None supplied",inline=False)
    e.add_field(name="Recorded strikes",value=f"**{count}** / {THRESHOLD} review threshold",inline=False)
    if disciplinary(kind,count):
        e.add_field(name="Disciplinary review recommended",value=RECOMMENDATION,inline=False)
    e.set_footer(text=f"Submitted by {staff} ({staff.id}) • Case {case_id}")
    return e


def modal_title(kind, rsn, display_name):
    # Discord modal titles are limited to 45 characters (including surrogate pairs).
    name = display_name if rsn == "Unlinked / verify manually" else rsn
    text = f"NOVUS | {kind} • {' '.join(name.split())}"
    return text.encode("utf-16-le")[:90].decode("utf-16-le", errors="ignore")


class ReviewModal(discord.ui.Modal):
    def __init__(self,cog,member,kind):
        super().__init__(title=modal_title(kind,primary_rsn(member),member.display_name),timeout=600)
        self.cog,self.member,self.kind = cog,member,kind
        self.reason = discord.ui.TextInput(max_length=300,placeholder="Rule or conduct issue")
        self.detail = discord.ui.TextInput(style=discord.TextStyle.paragraph,max_length=1800,
                                          placeholder="What happened? Include relevant rules and message links.")
        self.related = discord.ui.TextInput(required=False,max_length=350,placeholder="Other RSNs or Discord users")
        self.evidence = discord.ui.FileUpload(required=False,min_values=0,max_values=5)
        self.action = discord.ui.TextInput(style=discord.TextStyle.paragraph,max_length=500,
                                          placeholder="What was done, and by whom? Enter None if pending.")
        self.add_item(discord.ui.Label(text=f"Reason for {kind.lower()}",component=self.reason))
        self.add_item(discord.ui.Label(text="Incident description",component=self.detail))
        self.add_item(discord.ui.Label(text="Other members involved",component=self.related))
        self.add_item(discord.ui.Label(text="Supporting evidence",description="Upload up to 5 screenshots, clips or other files.",component=self.evidence))
        self.add_item(discord.ui.Label(text="Action taken",component=self.action))

    async def on_submit(self,interaction):
        # All outgoing messages disable mentions. Evidence is reuploaded only to the private case.
        fields = [(f"Reason for {self.kind.lower()}",self.reason.value.strip()),
                  ("Incident description",self.detail.value.strip()),
                  ("Other members involved",self.related.value.strip()),
                  ("Action taken",self.action.value.strip())]
        await self.cog.submit(interaction,self.member,self.kind,fields,tuple(self.evidence.values or ()))


async def evidence_files(attachments, size_limit):
    if len(attachments)>5 or any(a.size>size_limit for a in attachments):
        raise ValueError("Evidence exceeds the server's attachment limit.")
    files=[]
    try:
        for attachment in attachments:
            files.append(await attachment.to_file())
        return files
    except BaseException:
        for file in files:
            file.close()
        raise


class MemberReviews(commands.Cog):
    def __init__(self,bot):
        self.bot = bot
        self.store = ReviewStore(DATA_DIR / "member_reviews.sqlite3")
        self.lock = asyncio.Lock()

    async def cog_load(self):
        self.retry_alerts.start()

    async def cog_unload(self):
        self.retry_alerts.cancel()

    @app_commands.command(name="warn",description="Record a member warning in a private moderator archive.")
    @app_commands.guild_only()
    @app_commands.describe(member="Member being warned")
    async def warn(self,interaction:discord.Interaction,member:discord.Member):
        await self.open_modal(interaction,member,"Warning")

    @app_commands.command(name="strike",description="Record a member strike in a private moderator archive.")
    @app_commands.guild_only()
    @app_commands.describe(member="Member receiving the strike")
    async def strike(self,interaction:discord.Interaction,member:discord.Member):
        await self.open_modal(interaction,member,"Strike")

    async def open_modal(self,interaction,member,kind):
        if not staff_allowed(interaction):
            await interaction.response.send_message("Novus staff only.",ephemeral=True)
            return
        if member.bot or member.id == interaction.user.id:
            await interaction.response.send_message("Choose a different non-bot member.",ephemeral=True)
            return
        await interaction.response.send_modal(ReviewModal(self,member,kind))

    async def submit(self,interaction,member,kind,fields,attachments=()):
        if not staff_allowed(interaction):
            await interaction.response.send_message("Novus staff only.",ephemeral=True)
            return
        if any(not v for k,v in fields if k in (f"Reason for {kind.lower()}","Incident description","Action taken")):
            await interaction.response.send_message("Reason, description and action taken must not be blank.",ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True,thinking=True)
        async with self.lock:
            try:
                chat=await archive_destination(interaction.guild)
            except discord.HTTPException:
                log.exception("Member review archive permissions could not be verified")
                chat=None
            if not chat:
                await interaction.followup.send("Private moderator archive unavailable or permissions unsafe. Nothing recorded; contact Council.",ephemeral=True)
                return
            existing=self.store.get(interaction.id)
            if existing:
                await interaction.followup.send("This case was already recorded.",ephemeral=True)
                return
            count=self.store.strikes(member.id)+int(kind=="Strike")
            embed=case_embed(interaction.guild,member,interaction.user,kind,fields,interaction.id,count)
            # Neutral thread name avoids exposing identities in the shared parent.
            title=f"Member Review | {interaction.id}"
            files=[]
            thread=None
            try:
                if attachments:
                    if not chat.permissions_for(interaction.guild.me).attach_files:
                        await interaction.followup.send("Cannot attach evidence to the private archive. Nothing recorded.",ephemeral=True)
                        return
                    files=await evidence_files(attachments,interaction.guild.filesize_limit)
                    embed.add_field(name="Supporting evidence",value=f"{len(files)} file(s) attached below.",inline=False)
                thread=await chat.create_thread(name=title,type=discord.ChannelType.private_thread,
                                                invitable=False,auto_archive_duration=1440,
                                                reason="Confidential Novus disciplinary record")
                if not thread.is_private() or thread.parent_id!=chat.id or thread.invitable:
                    raise ValueError("Archive thread is not private and non-invitable")
                # No role/user mentions or invites: only current Manage Threads holders can see the case.
                kwargs={"files":files} if files else {}
                await thread.send(embed=embed,allowed_mentions=NONE,**kwargs)
            except (ValueError, OSError, asyncio.TimeoutError, discord.HTTPException):
                log.exception("Member review private archive delivery failed")
                await interaction.followup.send("Unable to complete the private case. No strike was added to the ledger; contact Council before retrying.",ephemeral=True)
                return
            finally:
                for file in files:
                    file.close()
            try:
                row=self.store.record(interaction.id,member.id,kind,interaction.user.id,thread.id)
            except sqlite3.Error:
                log.exception("Member review case %s needs ledger reconciliation",thread.id)
                await interaction.followup.send("Private case created, but ledger write failed. Contact Council before resubmitting.",ephemeral=True)
                return
            delivered=await self.notify(chat,row)
            status="Mod-chat notified." if delivered else "Mod-chat notification pending; automatic retry enabled."
            link=f" {thread.jump_url}" if archive_staff(interaction.user) else ""
            await interaction.followup.send(f"{kind} recorded in the private moderator archive.{link} {status}",ephemeral=True,allowed_mentions=NONE)

    async def notify(self,chat,row):
        marker=f"Case {row['case_id']}"
        try:
            # Recover a successful send if the process stopped before saving its message ID.
            async for msg in chat.history(limit=100):
                if msg.author.id == self.bot.user.id and any(e.footer.text == marker for e in msg.embeds):
                    self.store.notified(row["case_id"],msg.id)
                    return True
            # Parent mod-chat includes Trial Moderators. Never publish subject, reporter,
            # warning/strike type, strike count, evidence or escalation in this shared channel.
            embed=discord.Embed(title="NOVUS | Confidential Member Review",
                                color=CHAMPAGNE,timestamp=discord.utils.utcnow())
            embed.set_author(name="Member Reviews",icon_url=novus_icon_url(chat.guild))
            embed.description="A new confidential member review has been recorded. Moderator and above may access the private archive."
            # Older ledger rows can point to the legacy forum; do not link them in mod-chat.
            thread=chat.guild.get_thread(row["thread_id"])
            if thread is None:
                try:
                    thread=await chat.guild.fetch_channel(row["thread_id"])
                except discord.HTTPException:
                    thread=None
            if isinstance(thread,discord.Thread) and thread.is_private() and thread.parent_id==chat.id:
                embed.description+=f"\n**Private case:** <#{thread.id}>"
            embed.set_footer(text=marker)
            msg=await chat.send(embed=embed,allowed_mentions=NONE)
            self.store.notified(row["case_id"],msg.id)
            return True
        except (discord.HTTPException,sqlite3.Error):
            log.exception("Member review alert pending for case %s",row["case_id"])
            return False

    @tasks.loop(minutes=2)
    async def retry_alerts(self):
        guild=self.bot.get_guild(GUILD_ID)
        if guild is None:
            return
        async with self.lock:
            try:
                chat=await archive_destination(guild)
                if not chat:
                    return
                for row in self.store.pending():
                    await self.notify(chat,row)
            except (sqlite3.Error,discord.HTTPException):
                log.exception("Member review archive permission check or alert retry failed")

    @retry_alerts.before_loop
    async def before_retry(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(MemberReviews(bot))
