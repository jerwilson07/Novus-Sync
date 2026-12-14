"""Novus RWT review; only public clan text, human decisions, fail-open quarantine."""
import asyncio
import logging
import os
import sqlite3
from contextlib import closing

import discord
from discord.ext import commands
from novus_roles import COMMUNITY_CATEGORY_ID, GUILD_ID, MOD_CHAT_ID, STAFF_IDS
from rwt_detection import classify

log = logging.getLogger("WOMBot")
TITLE = "🟡 Novus | RWT Review"
AREA51_CHANNEL_ID = 1580675660811206837
NONE = discord.AllowedMentions.none()
EXAMPLE_KEY = "rwt_staff_review_example_20261213_v1"
EXAMPLE_LAYOUT_KEY = EXAMPLE_KEY + ":compact_v2"
EXAMPLE_FOOTER = "Example only · No moderation action or learning"
DECISIONS = {"dismiss": "Approved message", "confirm": "Confirmed violation", "unclear": "Inconclusive"}

class Store:
    def __init__(self, path="wom_multi.db"):
        self.path = path
        with closing(self.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS rwt_incidents (
                id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL, author_id INTEGER NOT NULL,
                content TEXT NOT NULL, pattern TEXT NOT NULL, score INTEGER NOT NULL, reason TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending', removed INTEGER NOT NULL DEFAULT 0,
                alert_id INTEGER, reviewer_id INTEGER, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                reviewed_at TEXT, restore_state TEXT NOT NULL DEFAULT '')""")
            db.execute("""CREATE TABLE IF NOT EXISTS rwt_feedback (
                pattern TEXT PRIMARY KEY, confirmed INTEGER NOT NULL DEFAULT 0,
                dismissed INTEGER NOT NULL DEFAULT 0)""")

    def example_posted(self, key=EXAMPLE_KEY):
        return self.example_message_id(key) is not None

    def example_message_id(self, key=EXAMPLE_KEY):
        with closing(self.connect()) as db:
            db.execute("CREATE TABLE IF NOT EXISTS rwt_demo_delivery (key TEXT PRIMARY KEY, message_id INTEGER NOT NULL)")
            row = db.execute("SELECT message_id FROM rwt_demo_delivery WHERE key=?", (key,)).fetchone()
            return row["message_id"] if row else None

    def record_example(self, message_id, key=EXAMPLE_KEY):
        with closing(self.connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS rwt_demo_delivery (key TEXT PRIMARY KEY, message_id INTEGER NOT NULL)")
            db.execute("INSERT OR IGNORE INTO rwt_demo_delivery VALUES (?,?)", (key,message_id))

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def adjustments(self):
        with closing(self.connect()) as db:
            return {r["pattern"]: max(-12, min(12, 2*r["confirmed"]-4*r["dismissed"]))
                    for r in db.execute("SELECT * FROM rwt_feedback")}

    def insert(self, message, match):
        with closing(self.connect()) as db, db:
            return db.execute("""INSERT OR IGNORE INTO rwt_incidents
                (id,channel_id,author_id,content,pattern,score,reason) VALUES (?,?,?,?,?,?,?)""",
                (message.id,message.channel.id,message.author.id,message.content,
                 match.pattern,match.score,match.reason)).rowcount == 1

    def get(self, message_id):
        with closing(self.connect()) as db:
            return db.execute("SELECT * FROM rwt_incidents WHERE id=?", (message_id,)).fetchone()

    def alert(self, message_id, alert_id):
        with closing(self.connect()) as db, db:
            db.execute("UPDATE rwt_incidents SET alert_id=? WHERE id=?", (alert_id,message_id))

    def abandon(self, message_id):
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM rwt_incidents WHERE id=? AND alert_id IS NULL", (message_id,))

    def removed(self, message_id):
        with closing(self.connect()) as db, db:
            db.execute("UPDATE rwt_incidents SET removed=1 WHERE id=?", (message_id,))

    def resolve(self, message_id, decision, reviewer):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM rwt_incidents WHERE id=?", (message_id,)).fetchone()
            if not row or row["status"] != "pending":
                return False
            db.execute("""UPDATE rwt_incidents SET status=?,reviewer_id=?,reviewed_at=CURRENT_TIMESTAMP
                WHERE id=?""", (decision,reviewer,message_id))
            if decision in ("confirm","dismiss"):
                db.execute("INSERT OR IGNORE INTO rwt_feedback(pattern) VALUES (?)", (row["pattern"],))
                column = "confirmed" if decision == "confirm" else "dismissed"
                db.execute(f"UPDATE rwt_feedback SET {column}={column}+1 WHERE pattern=?", (row["pattern"],))
            return True

    def restored(self, message_id, state):
        with closing(self.connect()) as db, db:
            db.execute("UPDATE rwt_incidents SET restore_state=? WHERE id=?", (state,message_id,))

def test_channel_enabled(channel, enabled):
    return (enabled and isinstance(channel, discord.TextChannel)
            and channel.guild.id == GUILD_ID and channel.id == AREA51_CHANNEL_ID)


def public_channel(channel):
    # Only the canonical Community category; private threads are never scanned.
    if isinstance(channel, discord.Thread):
        if channel.type == discord.ChannelType.private_thread:
            return False
        channel = channel.parent
    if not isinstance(channel, (discord.TextChannel, discord.ForumChannel, discord.VoiceChannel, discord.StageChannel)):
        return False
    return (channel.guild.id == GUILD_ID and channel.id != MOD_CHAT_ID
            and channel.category_id == COMMUNITY_CATEGORY_ID)

def private_staff_channel(guild):
    channel = guild.get_channel(MOD_CHAT_ID)
    if not isinstance(channel, discord.TextChannel) or not guild.me:
        return None
    if channel.permissions_for(guild.default_role).view_channel:
        return None
    # Fail closed for nonstaff role access and nonstaff member overrides.
    bot_roles = {r.id for r in guild.me.roles if r.managed}
    for role in guild.roles:
        if role.id not in STAFF_IDS and role.id not in bot_roles and channel.permissions_for(role).view_channel:
            # Managed integration roles cannot be assigned to normal members.
            if not role.is_bot_managed():
                return None
    for target, overwrite in channel.overwrites.items():
        if isinstance(target, discord.Member) and overwrite.view_channel is True:
            if not target.bot and not any(r.id in STAFF_IDS for r in target.roles):
                return None
    perms = channel.permissions_for(guild.me)
    return channel if perms.view_channel and perms.send_messages and perms.embed_links else None

def embed_for(row, example=False):
    status = DECISIONS.get(row["status"], "Pending staff review")
    embed = discord.Embed(title=TITLE, color=0xF0B232)
    embed.add_field(name="Member",value="Example member" if example else f'<@{row["author_id"]}>',inline=False)
    # Escape formatting and mentions; original text is retained in SQLite.
    body = discord.utils.escape_mentions(discord.utils.escape_markdown(row["content"]))
    link = "Jump to message (shown on real alerts)" if example else (
        f'[Jump to message](https://discord.com/channels/{GUILD_ID}/{row["channel_id"]}/{row["id"]})'
        + (" (deleted; evidence above)" if row["removed"] else ""))
    available = 1024 - len(link) - 1
    if len(body) > available:
        body = body[:available-1] + "…"
    embed.add_field(name="Message",value=(body or "(empty)")+"\n"+link,inline=False)
    embed.add_field(name="Reason",value=row["reason"],inline=False)
    embed.add_field(name="Detection score",value=str(row["score"]),inline=True)
    visibility = "Quarantined" if row["removed"] else "Not removed"
    if row["restore_state"] == "Reposted with original-author attribution.":
        visibility = "Reposted"
    embed.add_field(name="Status",value=status + " · " + visibility,inline=False)
    if row["reviewer_id"]:
        embed.add_field(name="Reviewed by",value=f'<@{row["reviewer_id"]}>',inline=True)
    if row["restore_state"]:
        embed.add_field(name="Restoration",value=row["restore_state"],inline=False)
    return embed

class ReviewButton(discord.ui.DynamicItem[discord.ui.Button], template=r"novus:rwt:(?P<id>[0-9]+):(?P<decision>confirm|dismiss|unclear)"):
    def __init__(self, message_id, decision):
        labels = {"confirm":"Quarantine","dismiss":"Approve Message","unclear":"Inconclusive"}
        super().__init__(discord.ui.Button(label=labels[decision],
            style={"confirm":discord.ButtonStyle.danger,"dismiss":discord.ButtonStyle.success,"unclear":discord.ButtonStyle.secondary}[decision],
            custom_id=f"novus:rwt:{message_id}:{decision}"))
        self.message_id = message_id
        self.decision = decision

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]),match["decision"])

    async def callback(self, interaction):
        cog = interaction.client.get_cog("RWTMonitoring")
        if cog is None:
            await interaction.response.send_message("RWT review is unavailable.", ephemeral=True)
            return
        await cog.review(interaction,self.message_id,self.decision)

def view_for(row):
    view = discord.ui.View(timeout=None)
    if row["status"] == "pending":
        for decision in DECISIONS:
            view.add_item(ReviewButton(row["id"],decision))
    return view

def example_payload():
    row = {"author_id":0,"channel_id":0,"content":"Anyone looking to get rid of some GP?",
           "reason":"Possible GP transaction using indirect disposal language; payment is not explicit.",
           "score":74,"status":"pending","removed":0,"reviewer_id":None,"restore_state":"","id":0}
    embed = embed_for(row, example=True)
    embed.title = TITLE + " · Example"
    embed.set_footer(text=EXAMPLE_FOOTER)
    view = discord.ui.View(timeout=None)
    for decision in DECISIONS:
        button = ReviewButton(0,decision).item
        view.add_item(discord.ui.Button(label=button.label,style=button.style,disabled=True,
                                       custom_id="rwt-example:"+decision))
    return embed,view


class RWTMonitoring(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.store = Store()
        self.lock = asyncio.Lock()
        self.enabled = os.getenv("NOVUS_RWT_ENABLED","true").lower() == "true"
        self.test_enabled = os.getenv("NOVUS_RWT_AREA51_TEST","false").lower() == "true"
        # Start in review-only unless live quarantine is explicitly enabled.
        self.quarantine = os.getenv("NOVUS_RWT_QUARANTINE","false").lower() == "true"

    async def cog_load(self):
        self.bot.add_dynamic_items(ReviewButton)
        log.info("RWT monitoring configured: enabled=%s quarantine=%s message_content=%s",
                 self.enabled,self.quarantine,self.bot.intents.message_content)

    async def cog_unload(self):
        self.bot.remove_dynamic_items(ReviewButton)

    @commands.Cog.listener()
    async def on_ready(self):
        # One demonstration in private mod-chat, not a recurring post.
        async with self.lock:
            if self.store.example_posted(EXAMPLE_LAYOUT_KEY):
                return
            guild = self.bot.get_guild(GUILD_ID)
            channel = private_staff_channel(guild) if guild else None
            if not channel or not channel.permissions_for(guild.me).read_message_history:
                log.warning("RWT review example not posted: private staff channel or history access unavailable")
                return
            try:
                message = None
                prior_id = self.store.example_message_id()
                if prior_id:
                    try:
                        candidate = await channel.fetch_message(prior_id)
                        if candidate.author.id == self.bot.user.id and any(
                                e.title == TITLE + " · Example" and e.footer.text == EXAMPLE_FOOTER
                                for e in candidate.embeds):
                            message = candidate
                    except discord.NotFound:
                        pass
                if message is None:
                    async for candidate in channel.history(limit=100):
                        if candidate.author.id == self.bot.user.id and any(
                                e.title == TITLE + " · Example" and e.footer.text == EXAMPLE_FOOTER
                                for e in candidate.embeds):
                            message = candidate
                            break
                embed,view = example_payload()
                if message is not None:
                    await message.edit(embed=embed,view=view,allowed_mentions=NONE)
                    log.info("RWT staff review example updated: %s",message.jump_url)
                elif prior_id:
                    return
                else:
                    message = await channel.send(embed=embed,view=view,allowed_mentions=NONE)
                    log.info("RWT staff review example posted: %s",message.jump_url)
                self.store.record_example(message.id)
                self.store.record_example(message.id, EXAMPLE_LAYOUT_KEY)
            except discord.HTTPException:
                log.exception("RWT staff review example delivery failed")

    @commands.Cog.listener()
    async def on_message(self, message):
        await self.inspect(message)

    @commands.Cog.listener()
    async def on_message_edit(self, before, after):
        if before.content != after.content:
            await self.inspect(after)

    async def inspect(self, message):
        if not self.enabled or not message.guild or message.author.bot or message.webhook_id:
            return
        if not isinstance(message.author,discord.Member):
            return
        if test_channel_enabled(message.channel,self.test_enabled):
            if any(r.id in STAFF_IDS for r in message.author.roles):
                await self.test_message(message)
            return
        if not public_channel(message.channel):
            return
        # Do not retain or log ordinary chat.
        match = classify(message.content,self.store.adjustments())
        if not match or match.action == "ignore":
            return
        async with self.lock:
            channel = private_staff_channel(message.guild)
            if not channel:
                log.warning("RWT staff destination unavailable or not private; message left untouched")
                return
            if not self.store.insert(message,match):
                return
            try:
                row = self.store.get(message.id)
                alert = await channel.send(embed=embed_for(row),view=view_for(row),allowed_mentions=NONE)
            except Exception:
                self.store.abandon(message.id)
                log.exception("RWT evidence delivery failed; message left untouched")
                return
            self.store.alert(message.id,alert.id)
            # Preserve text-only evidence before deletion. Attachments/stickers remain for human review.
            if (self.quarantine and match.action=="quarantine" and not message.attachments
                    and not message.stickers and message.channel.permissions_for(message.guild.me).manage_messages):
                try:
                    # Avoid deleting a message edited into harmless text since detection.
                    current = await message.channel.fetch_message(message.id)
                    if current.content == message.content and not current.attachments and not current.stickers:
                        await current.delete()
                        self.store.removed(message.id)
                except discord.HTTPException:
                    log.warning("RWT quarantine failed for message ID %s",message.id)
                row = self.store.get(message.id)
                try:
                    await alert.edit(embed=embed_for(row),view=view_for(row),allowed_mentions=NONE)
                except discord.HTTPException:
                    log.warning("RWT alert status refresh failed for message ID %s",message.id)

    async def test_message(self, message):
        # Simulation alerts only; no incidents, deletion or learning updates.
        match = classify(message.content,self.store.adjustments())
        action = match.action if match else "ignore"
        score = match.score if match else 0
        labels = {"ignore":"Not flagged","review":"Flagged for review","quarantine":"Would quarantine"}
        color = {"ignore":0x248046,"review":0xF0B232,"quarantine":0xED4245}[action]
        embed = discord.Embed(title="RWT Test", description=labels[action], color=color)
        if match:
            embed.add_field(name="Score",value=str(score))
            embed.add_field(name="Reason",value=match.reason,inline=False)
        embed.add_field(name="Original Message",value=f"[Jump to message]({message.jump_url})",inline=False)
        embed.set_footer(text="Simulation only · No learning or deletion")
        if action != "ignore":
            channel = private_staff_channel(message.guild)
            if channel:
                try:
                    await channel.send(embed=embed,allowed_mentions=NONE)
                except discord.HTTPException:
                    log.warning("RWT Area 51 test alert delivery failed")
        try:
            await message.reply(embed=embed,mention_author=False,allowed_mentions=NONE)
            log.info("RWT Area 51 test: message_id=%s action=%s score=%s",message.id,action,score)
        except discord.HTTPException:
            log.warning("RWT Area 51 test response failed")

    async def quarantine_reviewed(self, guild, row):
        """Remove only the exact reviewed text in an in-scope channel."""
        if row["removed"]:
            return None
        channel = guild.get_channel_or_thread(row["channel_id"])
        if not public_channel(channel) or not guild.me:
            return "Original channel is unavailable or outside Community. No action taken."
        perms = channel.permissions_for(guild.me)
        if not (perms.manage_messages and perms.read_message_history):
            return "Missing Manage Messages or Read Message History. Review remains open."
        try:
            current = await channel.fetch_message(row["id"])
            if (current.author.id != row["author_id"] or current.content != row["content"]
                    or current.attachments or current.stickers):
                return "Message changed or contains attachments/stickers. Inspect it manually; review remains open."
            await current.delete()
        except discord.NotFound:
            return "Original message is no longer available. No deletion or learning update recorded."
        except discord.HTTPException:
            return "Could not remove the message. Review remains open; retry or inspect manually."
        self.store.removed(row["id"])
        return None

    async def review(self, interaction, message_id, decision):
        if (not interaction.guild or interaction.guild.id != GUILD_ID
                or interaction.channel_id != MOD_CHAT_ID or not isinstance(interaction.user,discord.Member)
                or not any(r.id in STAFF_IDS for r in interaction.user.roles)
                or not private_staff_channel(interaction.guild)):
            await interaction.response.send_message("Novus staff only.",ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        async with self.lock:
            row = self.store.get(message_id)
            if not row or not interaction.message or row["alert_id"] != interaction.message.id:
                await interaction.followup.send("Review record not found.",ephemeral=True)
                return
            if row["status"] != "pending":
                await interaction.followup.send("Already reviewed.",ephemeral=True)
                return
            if decision not in DECISIONS:
                await interaction.followup.send("Unknown review decision.",ephemeral=True)
                return
            if decision == "confirm":
                error = await self.quarantine_reviewed(interaction.guild,row)
                if error:
                    await interaction.followup.send(error,ephemeral=True)
                    return
            if not self.store.resolve(message_id,decision,interaction.user.id):
                await interaction.followup.send("Already reviewed.",ephemeral=True)
                return
            if decision=="dismiss" and row["removed"]:
                channel = interaction.guild.get_channel_or_thread(row["channel_id"])
                state = "Manual restoration needed."
                if public_channel(channel):
                    try:
                        # No impersonation, pings, or embeds; clearly attributed bot repost.
                        text = discord.utils.escape_mentions(row["content"])
                        header = f'**Restored by Novus staff** · original author <@{row["author_id"]}>\n'
                        if len(header)+len(text)<=2000:
                            await channel.send(header+text,allowed_mentions=NONE,suppress_embeds=True)
                            state = "Reposted with original-author attribution."
                    except discord.HTTPException:
                        pass
                self.store.restored(message_id,state)
            row = self.store.get(message_id)
            try:
                await interaction.message.edit(embed=embed_for(row),view=view_for(row),allowed_mentions=NONE)
            except discord.HTTPException:
                log.warning("RWT decision recorded but alert refresh failed for %s",message_id)
            await interaction.followup.send("Review recorded.",ephemeral=True)

async def setup(bot):
    await bot.add_cog(RWTMonitoring(bot))
