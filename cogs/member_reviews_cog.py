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
from novus_channels import GUILD_ID, MOD_CHAT_ID, MEMBER_REVIEWS_ID
from novus_roles import STAFF_IDS

log = logging.getLogger("WOMBot")
NONE = discord.AllowedMentions.none()
THRESHOLD = 3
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


def destinations(guild):
    forum = guild.get_channel(MEMBER_REVIEWS_ID)
    chat = guild.get_channel(MOD_CHAT_ID)
    if (private_destination(guild, forum, discord.ForumChannel)
            and private_destination(guild, chat, discord.TextChannel)):
        return forum, chat
    return None, None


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

    @app_commands.command(name="warn",description="Record a member warning in the private staff forum.")
    @app_commands.guild_only()
    @app_commands.describe(member="Member being warned")
    async def warn(self,interaction:discord.Interaction,member:discord.Member):
        await self.open_modal(interaction,member,"Warning")

    @app_commands.command(name="strike",description="Record a member strike in the private staff forum.")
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
            forum,chat=destinations(interaction.guild)
            if not forum or not chat or not forum.permissions_for(interaction.user).view_channel:
                await interaction.followup.send("Private staff destinations unavailable or permissions changed. Nothing recorded.",ephemeral=True)
                return
            existing=self.store.get(interaction.id)
            if existing:
                await interaction.followup.send(f"Case already recorded: <#{existing['thread_id']}>.",ephemeral=True)
                return
            count=self.store.strikes(member.id)+int(kind=="Strike")
            embed=case_embed(interaction.guild,member,interaction.user,kind,fields,interaction.id,count)
            title=f"{kind} | {member.display_name} | {interaction.id}"[:100]
            # Respect required forum tags without inventing a tag or changing channel settings.
            tags=[t for t in forum.available_tags if t.name.casefold() in {kind.casefold(),kind.casefold()+"s"}]
            if forum.flags.require_tag and not tags:
                await interaction.followup.send("Member reviews requires a matching Warning or Strike forum tag. Nothing recorded.",ephemeral=True)
                return
            files=[]
            try:
                if attachments:
                    if not forum.permissions_for(interaction.guild.me).attach_files:
                        await interaction.followup.send("Cannot attach evidence to the private forum. Nothing recorded.",ephemeral=True)
                        return
                    files=await evidence_files(attachments,interaction.guild.filesize_limit)
                    embed.add_field(name="Supporting evidence",value=f"{len(files)} file(s) attached below.",inline=False)
                kwargs={"files":files} if files else {}
                result=await forum.create_thread(name=title,embed=embed,applied_tags=tags[:1],allowed_mentions=NONE,**kwargs)
            except (ValueError, OSError, asyncio.TimeoutError, discord.HTTPException):
                log.exception("Member review forum creation failed")
                await interaction.followup.send("Unable to create the case or attach evidence. Check the forum before retrying; no strike was added to the ledger.",ephemeral=True)
                return
            finally:
                for file in files:
                    file.close()
            try:
                row=self.store.record(interaction.id,member.id,kind,interaction.user.id,result.thread.id)
            except sqlite3.Error:
                log.exception("Member review case %s needs ledger reconciliation",result.thread.id)
                await interaction.followup.send(f"Case created: {result.thread.jump_url}. Ledger write failed; contact Council before resubmitting.",ephemeral=True)
                return
            delivered=await self.notify(chat,row)
            status="Mod-chat notified." if delivered else "Mod-chat notification pending; automatic retry enabled."
            await interaction.followup.send(f"{kind} recorded: {result.thread.jump_url}. {status}",ephemeral=True,allowed_mentions=NONE)

    async def notify(self,chat,row):
        marker=f"Case {row['case_id']}"
        try:
            # Recover a successful send if the process stopped before saving its message ID.
            async for msg in chat.history(limit=100):
                if msg.author.id == self.bot.user.id and any(e.footer.text == marker for e in msg.embeds):
                    self.store.notified(row["case_id"],msg.id)
                    return True
            kind,count=row["kind"],row["strike_count"]
            escalation=disciplinary(kind,count)
            embed=discord.Embed(title="NOVUS | Disciplinary Review Required" if escalation else f"NOVUS | {kind} Recorded",
                                color=DIARY_RED if escalation else CHAMPAGNE,timestamp=discord.utils.utcnow())
            embed.set_author(name="Member Reviews",icon_url=novus_icon_url(chat.guild))
            embed.description=f"**Member:** <@{row['member_id']}>\n**Submitted by:** <@{row['staff_id']}>\n**Action:** {kind}\n**Recorded strikes:** {count}/{THRESHOLD}\n**Case:** <#{row['thread_id']}>"
            if escalation:
                embed.add_field(name="Recommended action",value=RECOMMENDATION,inline=False)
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
        _,chat=destinations(guild)
        if not chat:
            return
        async with self.lock:
            try:
                for row in self.store.pending():
                    await self.notify(chat,row)
            except sqlite3.Error:
                log.exception("Member review alert retry failed")

    @retry_alerts.before_loop
    async def before_retry(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(MemberReviews(bot))
