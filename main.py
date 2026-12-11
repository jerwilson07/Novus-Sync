import aiohttp
import discord
from novus_logging import check, bind_novus_ui, start_check_migration, notice
from discord.ext import commands
import sqlite3
import datetime
import logging
import os
import sys
import asyncio
from prompt_toolkit import PromptSession
from prompt_toolkit.history import InMemoryHistory
from dotenv import load_dotenv
from common import WOM_API_KEY
from tenure_history import initialize_tenure_tables
from novus_logging import LoggedCommandTree, configure_logging, start_logged_task


# ============================================================
# LOGGING
# ============================================================

logger = logging.getLogger("WOMBot")


# ============================================================
# PROJECT / DATA PATHS
# ============================================================

# Keep code/config paths anchored to the project folder even if
# the process working directory changes.
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
COGS_DIR = os.path.join(PROJECT_ROOT, "cogs")

# Load local environment variables when running on your PC.
# Railway environment variables work normally without config.env.
load_dotenv(
    dotenv_path=os.path.join(
        PROJECT_ROOT,
        "config.env"
    )
)


# ============================================================
# CONFIGURATION
# ============================================================

if __name__ == "__main__":
    configure_logging("Novus Role Sync")

TOKEN = os.getenv("DISCORD_BOT_TOKEN")
OWNER_ID = os.getenv("BOT_OWNER_ID")

# Railway:
#   Attach a persistent Volume and mount it at /data.
#   Set NOVUS_DATA_DIR=/data in Railway Variables.
#
# Local PC:
#   Leave NOVUS_DATA_DIR unset and the database/backups remain
#   inside the project folder.

configured_data_dir = os.getenv("NOVUS_DATA_DIR")

if configured_data_dir:
    DATA_DIR = os.path.abspath(
        configured_data_dir
    )
    STORAGE_MODE = "persistent"
else:
    DATA_DIR = PROJECT_ROOT
    STORAGE_MODE = "local"

try:
    os.makedirs(
        DATA_DIR,
        exist_ok=True
    )
except Exception as e:
    logger.critical(
        f"Could not create/access data directory "
        f"{DATA_DIR}: {e}"
    )
    sys.exit(1)

if not os.access(
    DATA_DIR,
    os.W_OK
):
    logger.critical(
        f"Data directory is not writable: "
        f"{DATA_DIR}"
    )
    sys.exit(1)

DB_PATH = os.path.join(
    DATA_DIR,
    "wom_multi.db"
)

BACKUP_DIR = os.path.join(
    DATA_DIR,
    "backups"
)

try:
    os.makedirs(
        BACKUP_DIR,
        exist_ok=True
    )
except Exception as e:
    logger.critical(
        f"Could not create/access backup directory "
        f"{BACKUP_DIR}: {e}"
    )
    sys.exit(1)

# Several existing cogs intentionally use relative paths such as
# "wom_multi.db" and "backups/".
#
# Running from DATA_DIR makes those existing relative paths use
# the persistent Railway Volume automatically without rewriting
# every cog.
os.chdir(
    DATA_DIR
)

logger.info(
    f"Storage mode: {STORAGE_MODE}"
)
logger.info(
    f"Data directory: {DATA_DIR}"
)
logger.info(
    f"SQLite database: {DB_PATH}"
)
logger.info(
    f"Backup directory: {BACKUP_DIR}"
)

if not TOKEN:
    logger.critical(
        "DISCORD_BOT_TOKEN environment variable "
        "not set. Exiting."
    )
    sys.exit(1)

if not WOM_API_KEY:
    logger.warning(
        "WOM_API_KEY environment variable not set. "
        "Running with Wise Old Man's "
        "unauthenticated rate limit."
    )

if not OWNER_ID:
    logger.warning(
        "BOT_OWNER_ID environment variable not set. "
        "Owner commands will not be available."
    )
    OWNER_ID = None
else:
    try:
        OWNER_ID = int(
            OWNER_ID
        )
    except ValueError:
        logger.critical(
            "BOT_OWNER_ID must be a valid integer. "
            "Exiting."
        )
        sys.exit(1)


# ============================================================
# DATABASE HELPERS
# ============================================================

def get_table_columns(
    cursor: sqlite3.Cursor,
    table_name: str
) -> set[str]:
    """
    Return the current column names for a SQLite table.
    """

    cursor.execute(
        f"PRAGMA table_info({table_name})"
    )

    return {
        column[1]
        for column in cursor.fetchall()
    }


# ============================================================
# DATABASE SETUP
# ============================================================

def init_db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.execute("PRAGMA journal_mode=WAL")
    c = conn.cursor()

    # --------------------------------------------------------
    # BASE TABLES
    # --------------------------------------------------------

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS guild_configs (
            guild_id INTEGER PRIMARY KEY,
            group_id INTEGER,
            last_sync TEXT,
            inactive_since TEXT,
            log_channel_id INTEGER
        )
        """
    )

    # Primary RSN for each Discord member.
    c.execute(
        """
        CREATE TABLE IF NOT EXISTS links (
            guild_id INTEGER,
            discord_id INTEGER,
            rsn TEXT,
            wom_id INTEGER,
            PRIMARY KEY (guild_id, discord_id)
        )
        """
    )

    # Additional clan accounts belonging to the same Discord member.
    c.execute(
        """
        CREATE TABLE IF NOT EXISTS alt_links (
            guild_id INTEGER,
            discord_id INTEGER,
            rsn TEXT,
            wom_id INTEGER,
            PRIMARY KEY (guild_id, discord_id, rsn)
        )
        """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS role_mappings (
            guild_id INTEGER,
            wom_role TEXT,
            discord_role_id INTEGER,
            PRIMARY KEY (guild_id, wom_role)
        )
        """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS bot_stats (
            key TEXT PRIMARY KEY,
            value TEXT
        )
        """
    )

    # Preserve cumulative clan tenure independently of Discord links.
    initialize_tenure_tables(c)

    # --------------------------------------------------------
    # DATABASE MIGRATIONS
    # --------------------------------------------------------

    guild_columns = get_table_columns(
        c,
        "guild_configs"
    )

    if "inactive_since" not in guild_columns:
        c.execute(
            "ALTER TABLE guild_configs "
            "ADD COLUMN inactive_since TEXT"
        )
        guild_columns.add(
            "inactive_since"
        )

    if "log_channel_id" not in guild_columns:
        c.execute(
            "ALTER TABLE guild_configs "
            "ADD COLUMN log_channel_id INTEGER"
        )
        guild_columns.add(
            "log_channel_id"
        )

    if "nickname_enforcement" not in guild_columns:
        c.execute(
            "ALTER TABLE guild_configs "
            "ADD COLUMN nickname_enforcement "
            "INTEGER DEFAULT 0"
        )
        guild_columns.add(
            "nickname_enforcement"
        )

    if "last_change_timestamp" not in guild_columns:
        c.execute(
            "ALTER TABLE guild_configs "
            "ADD COLUMN last_change_timestamp TEXT"
        )
        guild_columns.add(
            "last_change_timestamp"
        )

    if "reminder_interval_days" not in guild_columns:
        c.execute(
            "ALTER TABLE guild_configs "
            "ADD COLUMN reminder_interval_days "
            "INTEGER DEFAULT 7"
        )
        guild_columns.add(
            "reminder_interval_days"
        )

    if "dm_notifications_on" not in guild_columns:
        c.execute(
            "ALTER TABLE guild_configs "
            "ADD COLUMN dm_notifications_on "
            "INTEGER DEFAULT 0"
        )
        guild_columns.add(
            "dm_notifications_on"
        )

    link_columns = get_table_columns(
        c,
        "links"
    )

    if "wom_id" not in link_columns:
        c.execute(
            "ALTER TABLE links "
            "ADD COLUMN wom_id INTEGER"
        )
        link_columns.add(
            "wom_id"
        )

    if "dm_notifications_on" not in link_columns:
        c.execute(
            "ALTER TABLE links "
            "ADD COLUMN dm_notifications_on "
            "INTEGER DEFAULT 1"
        )
        link_columns.add(
            "dm_notifications_on"
        )

    conn.commit()
    conn.close()

    logger.info(
        "Database initialized successfully."
    )


# ============================================================
# BOT DEFINITION
# ============================================================

class VerificationReviewButton(discord.ui.DynamicItem[discord.ui.Button], template=r"novus:verify:(?P<member_id>\d+)"):
    def __init__(self, member_id, label="Verify guest"):
        self.member_id = int(member_id)
        super().__init__(discord.ui.Button(label=label[:80], style=discord.ButtonStyle.secondary,
                                          custom_id=f"novus:verify:{self.member_id}"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["member_id"]), item.label or "Verify guest")

    async def callback(self, interaction):
        bot = interaction.client
        if not bot.verification_staff_allowed(interaction):
            await notice(interaction, False, "Only Novus staff in #mod-chat can use this button.", ephemeral=True)
            return
        # The explicitly labelled button is the staff member's confirmation.
        # Stale Remind buttons must not silently become direct-send controls.
        if self.item.label not in ("Send requested DM", "Send DM"):
            await notice(interaction, False, "Use the updated verification review card.", ephemeral=True)
            return
        await bot.send_verification_reminder(
            interaction, discord.Object(id=self.member_id), True, from_button=True)


class WOMBot(
    commands.Bot
):
    def __init__(
        self
    ):
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = os.getenv("EXPORT_MESSAGE_CONTENT_ENABLED", "").lower() == "true"

        super().__init__(
            command_prefix="!",
            intents=intents,
            owner_id=OWNER_ID,
            tree_cls=LoggedCommandTree,
        )

        self.http_session = None
        self.guild_command_cleanup_done = False
        self.verification_review_lock = asyncio.Lock()

    async def on_command_error(self, ctx, error):
        # Other bots (notably MEE6) own some ! commands in this server.
        # Do not log those messages as failures of Novus Role Sync.
        if isinstance(error, commands.CommandNotFound):
            return
        logger.error(
            "Unhandled prefix command error: %s", error,
            exc_info=(type(error), error, error.__traceback__),
        )

    async def standardize_report_footers(self):
        """One-time presentation migration; never alter controls, content or roles."""
        guild=self.get_guild(1532817291048124466)
        if not guild or not guild.me:return
        key="report_footer_clean_20261205_v2"
        with sqlite3.connect(DB_PATH) as conn:
            if conn.execute("SELECT 1 FROM bot_stats WHERE key=?",(key,)).fetchone():return
        edited=verified=failed=0
        # Recent active text channels; archived ticket threads are not reopened.
        for channel in guild.text_channels:
            perms=channel.permissions_for(guild.me)
            if not (perms.view_channel and perms.read_message_history):continue
            try:
                async for message in channel.history(limit=100):
                    if message.author.id!=self.user.id or not message.embeds:continue
                    revised=[];changed=False
                    for old in message.embeds:
                        e=old.copy()
                        ft=e.footer.text or "";title=e.title or "";target=None
                        if ft=="Novus Sync":
                            if title.startswith("Sync Complete"):target="Novus Sync - Staff Sync"
                            elif title.endswith("Membership Approved") or title=="Membership Reviewed":target="Novus Sync - Membership Approval"
                            elif title in ("RSN Updated","Verification Successful!"):target="Novus Sync - Verification"
                        elif ft=="NOVUS • Old School RuneScape":target="Novus Sync - Announcement"
                        elif ft=="NOVUS • Personal Bests":target="Novus Sync - Personal Bests"
                        elif ft=="Novus Membership • Raid Trial":target="Novus Sync - Raid Trial"
                        elif ft=="Novus Membership • Private staff review":target="Novus Sync - Trial Vouches"
                        elif ft=="Novus Membership • Staff review pending":target="Novus Sync - Application"
                        elif ft=="Novus Membership":
                            if title.endswith("Membership Approved") or title=="Membership Reviewed":target="Novus Sync - Membership Approval"
                            elif "Application" in title:target="Novus Sync - Application"
                        elif ft.startswith("Novus Membership • WOM: ") or ft.startswith("Wise Old Man • Last updated: "):
                            freshness=ft.split(" • ",1)[1]
                            if len(e.fields)<25 and len(e)+len(freshness)<5900:
                                idx=next((i for i,f in enumerate(e.fields) if f.name=="Data Status"),None)
                                if idx is None:e.add_field(name="Data Status",value=freshness,inline=False)
                                elif freshness not in e.fields[idx].value:
                                    field=e.fields[idx]
                                    if len(field.value)+len(freshness)+1>1024:revised.append(e);continue
                                    e.set_field_at(idx,name=field.name,value=freshness+"\n"+field.value,inline=field.inline)
                                target="Novus Sync - Eligibility Review"
                        elif ft.startswith("Novus Analytics • Council only • "):
                            # Only known monthly reports; legacy key recovery is
                            # replaced by the exact period title in analytics cog.
                            if title.startswith("✦ Monthly Novus Report |") or (" Council Report | " in title and title.startswith("✦ ")):
                                target="Novus Sync - Council Report"
                        elif ft.startswith("Missing history ≠ zero • Roster tracking began") and title=="Key context":
                            if len(e.fields)<25 and len(e)+len(ft)<5900:
                                e.add_field(name="Data coverage",value=ft,inline=False);target="Novus Sync - Council Report"
                        # Remove cosmetic labels only; leave recovery markers and useful evidence intact.
                        cosmetic = {"Novus Sync - Membership Approval", "Novus Sync - Verification",
                                    "Novus Sync - Trial Membership", "Novus Sync - Announcement",
                                    "Novus Sync - Personal Bests"}
                        if ft in cosmetic or target in cosmetic:
                            e.remove_footer();changed=True
                        elif ft=="Update WOM and RuneProfile after completing tasks.\nNovus Sync - Raid Prep Program":
                            e.set_footer(text="Update WOM and RuneProfile after completing tasks.");changed=True
                        elif target and target!=ft:
                            e.set_footer(text=target);changed=True
                        revised.append(e)
                    if not changed or sum(map(len,revised))>6000:continue
                    try:
                        response=await message.edit(embeds=revised,allowed_mentions=discord.AllowedMentions.none())
                        edited+=1
                        if [e.footer.text for e in response.embeds]==[e.footer.text for e in revised]:verified+=1
                        else:
                            current=await channel.fetch_message(message.id)
                            if [e.footer.text for e in current.embeds]==[e.footer.text for e in revised]:verified+=1
                            else:failed+=1
                    except discord.HTTPException:failed+=1
                    await asyncio.sleep(.25)
            except discord.HTTPException:failed+=1
        if not failed:
            with sqlite3.connect(DB_PATH) as conn:
                conn.execute("INSERT OR REPLACE INTO bot_stats(key,value) VALUES (?,?)",(key,"complete"))
        logger.info("Novus Sync report footer migration edited=%s verified=%s failed=%s",edited,verified,failed)

    # Staff-reviewed, individual verification assistance. No automatic DMs.
    VERIFICATION_GUILD = 1532817291048124466
    VERIFICATION_ROLE = 1533530993393401989
    VERIFICATION_CHANNEL = 1533538493714792539
    VERIFICATION_MOD_CHAT = 1532835276567613531
    VERIFICATION_STAFF = {1532829195657285843, 1532830356875513906,
                          1532830960062693396, 1533587986204069908}

    def verification_candidate(self, member):
        excluded = self.VERIFICATION_STAFF | {self.VERIFICATION_ROLE, 1534651761246212238}
        return not member.bot and not any(role.id in excluded for role in member.roles)

    def verification_staff_allowed(self, interaction):
        return (interaction.guild_id == self.VERIFICATION_GUILD
                and interaction.channel_id == self.VERIFICATION_MOD_CHAT
                and isinstance(interaction.user, discord.Member)
                and any(r.id in self.VERIFICATION_STAFF for r in interaction.user.roles))

    @staticmethod
    def verification_history(guild_id):
        # Account-ID matches only. Links/cache are evidence to review, not proof
        # of a completed /rsn or authorization to restore a removed role.
        sources = (
            ("rsn_spelling", "Submitted RSN", "spelling"),
            ("application_kc_cache", "Application cache", "rsn"),
            ("links", "Primary link", "rsn"),
            ("alt_links", "Alt link", "rsn"),
        )
        result = {}
        with sqlite3.connect(DB_PATH) as conn:
            for table, label, name_column in sources:
                exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
                if not exists:
                    continue
                rows = conn.execute(
                    f"SELECT DISTINCT discord_id FROM {table} WHERE guild_id=? AND {name_column} IS NOT NULL AND trim({name_column})!=''",
                    (guild_id,)).fetchall()
                for (discord_id,) in rows:
                    result.setdefault(int(discord_id), []).append(label)
        return result

    async def verification_review_post(self):
        key = "novus_verification_staff_review_20261201_v11"
        with sqlite3.connect(DB_PATH) as conn:
            if conn.execute("SELECT 1 FROM bot_stats WHERE key=?", (key,)).fetchone():
                return
            previous = conn.execute(
                "SELECT value FROM bot_stats WHERE key IN (?,?,?,?,?,?,?,?,?,?) ORDER BY key DESC",
                tuple(f"novus_verification_staff_review_20261201_v{i}" for i in range(1,11))
            ).fetchall()
        guild = self.get_guild(self.VERIFICATION_GUILD)
        if guild is None or guild.get_role(self.VERIFICATION_ROLE) is None:
            logger.warning("Verification review skipped: guild or Verified role unavailable")
            return
        channel = guild.get_channel(self.VERIFICATION_MOD_CHAT)
        if channel is None or channel.permissions_for(guild.default_role).view_channel:
            logger.warning("Verification review skipped: staff channel unavailable or public")
            return
        title = "NOVUS | Verification Review"

        def page_number(message):
            if message.author.id != self.user.id:
                return None
            if any(e.title == title for e in message.embeds):
                return 1
            if not message.flags.components_v2:
                return None
            for item in discord.ui.LayoutView.from_message(message).walk_children():
                if isinstance(item, discord.ui.TextDisplay):
                    first_line = item.content.split("\n", 1)[0]
                    prefix = f"## {title} · Page "
                    if first_line.startswith(prefix):
                        number = first_line[len(prefix):].split("/", 1)[0]
                        if number.isdigit():
                            return int(number)
                    elif first_line == f"## {title}":
                        return 1
            return None

        existing = {}
        for (message_id,) in previous:
            try:
                candidate = await channel.fetch_message(int(message_id))
            except (ValueError, discord.NotFound):
                continue
            page = page_number(candidate)
            if page is not None:
                existing.setdefault(page, candidate)
        async for message in channel.history(limit=100):
            page = page_number(message)
            if page is not None:
                existing.setdefault(page, message)

        # One record per Discord user ID, never expand linked RSNs or alts.
        by_id = {m.id: m async for m in guild.fetch_members(limit=None) if self.verification_candidate(m)}
        members = sorted(by_id.values(), key=lambda m: ((m.nick or m.name).casefold(), m.id))
        evidence = self.verification_history(guild.id)
        prior = {m.id: evidence[m.id] for m in members if m.id in evidence}
        logger.info("Verification history audit: candidates=%s prior_records=%s no_records=%s", len(members), len(prior), len(members)-len(prior))
        with sqlite3.connect(DB_PATH) as conn:
            statuses = {m.id: conn.execute("SELECT value FROM bot_stats WHERE key=?",
                (f"novus_verification_invitation:{guild.id}:{m.id}",)).fetchone() for m in members}
        # Each Section costs three components (section, text, button).
        # At most 12 rows plus header, separator and container fit Discord's 40-component limit.
        pages = [members[i:i+12] for i in range(0,len(members),12)] or [[]]
        message_ids = []
        for page, group in enumerate(pages, 1):
            heading = f"## {title}" + (f" · Page {page}/{len(pages)}" if len(pages)>1 else "")
            intro = (f"{heading}\n**{len(members)} unverified · {len(prior)} prior records**\n"
                     "Send a DM only for requested verification help. No repeat reminders.\n"
                     "-# <#1533538493714792539>")
            container = discord.ui.Container(discord.ui.TextDisplay(intro),
                                             discord.ui.Separator(),
                                             accent_colour=discord.Colour.blue())
            for member in group:
                status = statuses[member.id]
                button = VerificationReviewButton(member.id, "Send DM")
                self.apply_verification_button_status(button.item, "prior record" if member.id in prior else (status[0] if status else None))
                line = self.verification_display_name(member)
                if member.id in prior:
                    line += "\n-# " + " · ".join(prior[member.id])
                container.add_item(discord.ui.Section(discord.ui.TextDisplay(line), accessory=button))
            if not group:
                container.add_item(discord.ui.TextDisplay("No unverified guests found."))
            view = discord.ui.LayoutView(timeout=None)
            view.add_item(container)
            if page in existing:
                msg = await existing[page].edit(content=None, embeds=[], attachments=[], view=view,
                                                allowed_mentions=discord.AllowedMentions.none())
            else:
                msg = await channel.send(view=view, allowed_mentions=discord.AllowedMentions.none())
            message_ids.append(msg.id)
        for page, message in existing.items():
            if page > len(pages):
                await message.delete()
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("INSERT OR REPLACE INTO bot_stats(key,value) VALUES (?,?)", (key, str(message_ids[0])))
        logger.info("Posted inline verification review: %s candidates, messages %s", len(members), message_ids)

    @staticmethod
    def verification_display_name(member):
        # Display one server nickname (or Discord username) per Discord user ID.
        # A nickname containing multiple RSNs is a single label, never multiple recipients.
        name = discord.utils.escape_markdown(discord.utils.escape_mentions(member.nick or member.name))
        return name.replace("\n", " ").replace("\r", " ")[:200]

    @staticmethod
    def apply_verification_button_status(button, status):
        styles = {
            "sent": ("Sent", discord.ButtonStyle.success),
            "closed DMs": ("DMs Closed", discord.ButtonStyle.danger),
            "delivery unconfirmed": ("Unconfirmed", discord.ButtonStyle.secondary),
            "pending": ("Pending", discord.ButtonStyle.secondary),
            "verified": ("Verified", discord.ButtonStyle.success),
            "left": ("Left", discord.ButtonStyle.secondary),
            "ineligible": ("Ineligible", discord.ButtonStyle.secondary),
            "prior record": ("Review Role", discord.ButtonStyle.primary),
        }
        if status:
            button.label, button.style = styles.get(status, ("Attempted", discord.ButtonStyle.secondary))
            button.emoji = discord.PartialEmoji.from_str(check()) if status in ("sent", "verified") else discord.PartialEmoji.from_str("✖️" if status == "closed DMs" else "⚠️") if status in ("closed DMs", "delivery unconfirmed", "prior record") else None
            button.disabled = True
        else:
            button.emoji = None
            button.label = "Send DM"
            button.style = discord.ButtonStyle.secondary
            button.disabled = False

    async def verification_review_messages(self, channel):
        # Persist the exact page IDs, so older review cards remain editable.
        key = "novus_verification_review_page_ids"
        with sqlite3.connect(DB_PATH) as conn:
            saved = conn.execute("SELECT value FROM bot_stats WHERE key=?", (key,)).fetchone()
        ids = {int(x) for x in saved[0].split(",") if x.isdigit()} if saved else set()
        # The existing five review messages, confirmed in the deployment logs.
        ids.update((1577311752582865040, 1577313504485048492, 1577313505651073106,
                    1577313506905292894, 1577313508255604758))
        found = {}
        def is_review(message):
            if message.author.id != self.user.id or not message.flags.components_v2:
                return False
            view = discord.ui.LayoutView.from_message(message)
            return any(isinstance(item, discord.ui.TextDisplay)
                       and item.content.startswith("## NOVUS | Verification Review")
                       for item in view.walk_children())
        for mid in sorted(ids):
            try:
                message = await channel.fetch_message(mid)
            except discord.NotFound:
                continue
            if is_review(message):
                found[mid] = message
        if not saved:
            async for message in channel.history(limit=100):
                if message.id not in found and is_review(message):
                    found[message.id] = message
        if found:
            with sqlite3.connect(DB_PATH) as conn:
                conn.execute("INSERT OR REPLACE INTO bot_stats(key,value) VALUES (?,?)",
                             (key, ",".join(str(mid) for mid in sorted(found))))
        return list(found.values())

    async def refresh_verification_counts(self):
        # Keep completed rows visible; count only still-eligible accounts in
        # this review cohort. New guests are not silently added to old pages.
        async with self.verification_review_lock:
            guild = self.get_guild(self.VERIFICATION_GUILD)
            channel = guild.get_channel(self.VERIFICATION_MOD_CHAT) if guild else None
            if channel is None or guild.get_role(self.VERIFICATION_ROLE) is None or channel.permissions_for(guild.default_role).view_channel:
                return
            try:
                messages = await self.verification_review_messages(channel)
                if not messages:
                    return
                views = [(msg, discord.ui.LayoutView.from_message(msg, timeout=None)) for msg in messages]
                tracked = set()
                for _, view in views:
                    for item in view.walk_children():
                        if isinstance(item, discord.ui.Button) and (item.custom_id or "").startswith("novus:verify:"):
                            suffix = item.custom_id.rsplit(":", 1)[-1]
                            if suffix.isdigit():
                                tracked.add(int(suffix))
                current = {m.id: m async for m in guild.fetch_members(limit=None) if m.id in tracked}
                remaining = {mid for mid, m in current.items() if self.verification_candidate(m)}
                history = self.verification_history(guild.id)
                prior = remaining.intersection(history)
                count_line = f"**{len(remaining)} unverified · {len(prior)} prior records**"
                edits = 0
                for message, view in views:
                    changed = False
                    for item in view.walk_children():
                        if isinstance(item, discord.ui.TextDisplay) and item.content.startswith("## NOVUS | Verification Review"):
                            lines = item.content.split("\n")
                            if len(lines) > 1 and lines[1] != count_line:
                                lines[1] = count_line
                                item.content = "\n".join(lines)
                                changed = True
                        if not isinstance(item, discord.ui.Section):
                            continue
                        button = item.accessory
                        if not isinstance(button, discord.ui.Button) or not (button.custom_id or "").startswith("novus:verify:"):
                            continue
                        suffix = button.custom_id.rsplit(":", 1)[-1]
                        if not suffix.isdigit():
                            continue
                        mid = int(suffix)
                        if mid in remaining:
                            with sqlite3.connect(DB_PATH) as conn:
                                saved = conn.execute("SELECT value FROM bot_stats WHERE key=?", (f"novus_verification_invitation:{guild.id}:{mid}",)).fetchone()
                            status = "prior record" if mid in prior else (saved[0] if saved else None)
                            old = (button.label, button.style, button.disabled, str(button.emoji))
                            self.apply_verification_button_status(button, status)
                            changed |= old != (button.label, button.style, button.disabled, str(button.emoji))
                            continue
                        member = current.get(mid)
                        status = "left" if member is None else ("verified" if any(r.id == self.VERIFICATION_ROLE for r in member.roles) else "ineligible")
                        old = (button.label, button.style, button.disabled, str(button.emoji))
                        self.apply_verification_button_status(button, status)
                        changed |= old != (button.label, button.style, button.disabled, str(button.emoji))
                        if member is not None:
                            for child in item.children:
                                if isinstance(child, discord.ui.TextDisplay):
                                    name = self.verification_display_name(member)
                                    if child.content != name:
                                        child.content = name
                                        changed = True
                                    break
                    if changed:
                        await message.edit(view=view, allowed_mentions=discord.AllowedMentions.none())
                        edits += 1
                logger.info("Verification review count: tracked=%s unverified=%s prior=%s pages_updated=%s",
                            len(tracked), len(remaining), len(prior), edits)
                # Reconcile missed role events (including verifications before
                # success notices were introduced). The cohort was unverified
                # when collected; the notice also requires a saved sent result.
                for member in current.values():
                    if any(role.id == self.VERIFICATION_ROLE for role in member.roles):
                        await self.record_verification_reminder_success(member)
            except Exception:
                logger.exception("Verification review count refresh failed")

    async def cleanup_verification_delivery_notices(self):
        """Expire only our own plain-text verification delivery notices."""
        import re
        guild = self.get_guild(self.VERIFICATION_GUILD)
        channel = guild.get_channel(self.VERIFICATION_MOD_CHAT) if guild else None
        if channel is None or channel.permissions_for(guild.default_role).view_channel:
            return
        pattern = re.compile(r"Verification invitation to .+: \*\*(?:sent|closed DMs|delivery unconfirmed)\*\* \(staff: <@!?\d+>\)\.")
        try:
            after = discord.utils.utcnow() - datetime.timedelta(days=7)
            cleaned = 0
            async for message in channel.history(limit=1000, after=after):
                if (message.author.id != self.user.id or message.webhook_id or message.embeds
                        or message.components or message.attachments
                        or not pattern.fullmatch(message.content)):
                    continue
                with sqlite3.connect(DB_PATH) as conn:
                    conn.execute("INSERT OR IGNORE INTO bot_stats(key,value) VALUES (?,?)",
                                 (f"novus_verification_notice:{message.id}", f"{message.created_at.isoformat()} {message.content}"))
                delay = max(0, 90 - (discord.utils.utcnow() - message.created_at).total_seconds())
                try:
                    await message.delete(delay=delay or None)
                    cleaned += 1
                except discord.NotFound:
                    continue
            logger.info("Verification delivery notice expiry applied to %s existing notices", cleaned)
        except Exception:
            logger.exception("Verification delivery notice cleanup failed")

    async def initialize_verification_review(self):
        await self.verification_review_post()
        await self.refresh_verification_counts()
        await self.cleanup_verification_delivery_notices()

    async def refresh_verification_row(self, member_id, status, display_name=None):
        # Edit only our verification review cards, retaining every other control.
        # Serialize edits so simultaneous staff actions cannot overwrite one another.
        async with self.verification_review_lock:
            guild = self.get_guild(self.VERIFICATION_GUILD)
            channel = guild.get_channel(self.VERIFICATION_MOD_CHAT) if guild else None
            if channel is None or channel.permissions_for(guild.default_role).view_channel:
                return
            target = f"novus:verify:{member_id}"
            try:
                for message in await self.verification_review_messages(channel):
                    view = discord.ui.LayoutView.from_message(message, timeout=None)
                    children = list(view.walk_children())
                    if not any(isinstance(item, discord.ui.TextDisplay)
                               and item.content.startswith("## NOVUS | Verification Review")
                               for item in children):
                        continue
                    for section in children:
                        if not isinstance(section, discord.ui.Section):
                            continue
                        button = section.accessory
                        if not isinstance(button, discord.ui.Button) or button.custom_id != target:
                            continue
                        self.apply_verification_button_status(button, status)
                        if display_name is not None:
                            for child in section.children:
                                if isinstance(child, discord.ui.TextDisplay):
                                    child.content = display_name
                                    break
                        await message.edit(view=view, allowed_mentions=discord.AllowedMentions.none())
                        logger.info("Verification review row updated member=%s status=%s message=%s", member_id, status, message.id)
                        break
            except Exception:
                logger.exception("Verification review row update failed member=%s status=%s", member_id, status)

    async def record_verification_reminder_success(self, member):
        guild = member.guild
        channel = guild.get_channel(self.VERIFICATION_MOD_CHAT)
        if channel is None or channel.permissions_for(guild.default_role).view_channel:
            return
        sent_key = f"novus_verification_invitation:{guild.id}:{member.id}"
        success_key = f"novus_verification_reminder_success:{guild.id}:{member.id}"
        with sqlite3.connect(DB_PATH) as conn:
            sent = conn.execute("SELECT value FROM bot_stats WHERE key=?", (sent_key,)).fetchone()
            if not sent or sent[0] != "sent":
                return
            claimed = conn.execute("INSERT OR IGNORE INTO bot_stats(key,value) VALUES (?,?)",
                                   (success_key, "pending")).rowcount
        if not claimed:
            return
        try:
            message = await channel.send(
                f"{check()} **{self.verification_display_name(member)}** verified after receiving a reminder DM.",
                allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            logger.exception("Verification reminder success notice failed member=%s", member.id)
            return
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("UPDATE bot_stats SET value=? WHERE key=?", (str(message.id), success_key))
        logger.info("Verification reminder success member=%s message=%s", member.id, message.id)

    async def on_member_update(self, before, after):
        if after.guild.id != self.VERIFICATION_GUILD:
            return
        old_roles = {r.id for r in before.roles}
        new_roles = {r.id for r in after.roles}
        if self.VERIFICATION_ROLE not in old_roles and self.VERIFICATION_ROLE in new_roles:
            await self.record_verification_reminder_success(after)
            await self.refresh_verification_row(after.id, "verified", self.verification_display_name(after))
            await self.refresh_verification_counts()
        elif self.verification_candidate(before) != self.verification_candidate(after):
            await self.refresh_verification_counts()

    async def post_discord_departure(self, member):
        if member.bot:
            return
        guild = member.guild
        channel = guild.get_channel(self.VERIFICATION_MOD_CHAT)
        if channel is None or channel.permissions_for(guild.default_role).view_channel:
            logger.warning("Discord departure notice skipped: staff channel unavailable or public")
            return

        # The member-removal event retains the cached server nickname, if set.
        name = member.display_name.replace("\n", " ").replace("\r", " ")
        name = discord.utils.escape_markdown(discord.utils.escape_mentions(name))
        try:
            message = await channel.send(
                f"**{name}** has left the Discord server.",
                allowed_mentions=discord.AllowedMentions.none())
            logger.info("Discord departure notice posted member=%s message=%s", member.id, message.id)
        except discord.HTTPException:
            logger.exception("Discord departure notice failed member=%s", member.id)

    async def on_member_remove(self, member):
        if member.guild.id == self.VERIFICATION_GUILD:
            await self.post_discord_departure(member)
            await self.refresh_verification_row(member.id, "left", self.verification_display_name(member))
            if self.verification_candidate(member):
                await self.refresh_verification_counts()

    async def send_verification_reminder(self, interaction, member, requested, *, from_button=False):
        guild = interaction.guild
        if not self.verification_staff_allowed(interaction):
            await notice(interaction, False, "This command is restricted to Novus staff in #mod-chat.", ephemeral=True)
            return
        if not requested:
            await notice(interaction, False, "Only send when the guest has requested verification assistance.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=not from_button)
        if guild.get_role(self.VERIFICATION_ROLE) is None:
            await interaction.followup.send("Verified role unavailable; no DM sent.", ephemeral=True)
            return
        try:
            member = await guild.fetch_member(member.id)
        except discord.NotFound:
            await interaction.followup.send("This guest is no longer in the server; no DM sent.", ephemeral=True)
            await self.refresh_verification_row(member.id, "left")
            return
        except discord.HTTPException:
            await interaction.followup.send("Unable to confirm this member; no DM sent.", ephemeral=True)
            return
        if not self.verification_candidate(member):
            await interaction.followup.send("This account is no longer an eligible unverified guest.", ephemeral=True)
            status = "verified" if any(r.id == self.VERIFICATION_ROLE for r in member.roles) else "ineligible"
            await self.refresh_verification_row(member.id, status, self.verification_display_name(member))
            return
        if member.id in self.verification_history(guild.id):
            await interaction.followup.send("Prior account verification/link records found. Staff should review the missing role; no DM sent.", ephemeral=True)
            await self.refresh_verification_row(member.id, "prior record", self.verification_display_name(member))
            return
        key = f"novus_verification_invitation:{guild.id}:{member.id}"
        with sqlite3.connect(DB_PATH) as conn:
            claimed = conn.execute("INSERT OR IGNORE INTO bot_stats(key,value) VALUES (?,?)", (key, "pending")).rowcount
        if not claimed:
            await interaction.followup.send("An invitation was already attempted for this guest. No duplicate sent.", ephemeral=True)
            with sqlite3.connect(DB_PATH) as conn:
                saved = conn.execute("SELECT value FROM bot_stats WHERE key=?", (key,)).fetchone()
            if saved:
                await self.refresh_verification_row(member.id, saved[0], self.verification_display_name(member))
            return
        embed = discord.Embed(title="NOVUS | RSN Verification", colour=discord.Colour.green(),
            description="Hey! We noticed you haven't verified your RSN yet!\n\n"
            "Verifying gives you more complete access to our Discord's features, community channels, "
            "PvM resources, and opportunities to connect with fellow players.\n\n"
            "You don't need to be a clan member to verify, and there's no obligation to apply!\n\n"
            f"Head over to <#{self.VERIFICATION_CHANNEL}> to get started. "
            "We'd love to see you more involved in the Novus community!")
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="Verify RSN", style=discord.ButtonStyle.link,
            url=f"https://discord.com/channels/{guild.id}/{self.VERIFICATION_CHANNEL}"))
        status = "sent"
        try:
            await member.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            status = "closed DMs"
        except discord.HTTPException:
            status = "delivery unconfirmed"
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("UPDATE bot_stats SET value=? WHERE key=?", (status, key))
        if not from_button:
            await interaction.followup.send(f"Verification invitation: {status}.", ephemeral=True)
        # Prefer the latest role state if the guest verified during DM delivery.
        try:
            latest = await guild.fetch_member(member.id)
            row_status = "verified" if any(r.id == self.VERIFICATION_ROLE for r in latest.roles) else status
        except discord.NotFound:
            row_status = "left"
        except discord.HTTPException:
            row_status = status
        if row_status == "verified" and status == "sent":
            await self.record_verification_reminder_success(latest)
        await self.refresh_verification_row(member.id, row_status, self.verification_display_name(member))
        notice = await interaction.channel.send(
            f"Verification invitation to {self.verification_display_name(member)}: **{status}** (staff: {interaction.user.mention}).",
            allowed_mentions=discord.AllowedMentions.none(), delete_after=90)
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("INSERT OR IGNORE INTO bot_stats(key,value) VALUES (?,?)",
                         (f"novus_verification_notice:{notice.id}", f"{notice.created_at.isoformat()} {notice.content}"))

    async def on_ready(
        self
    ):
        logger.info(
            f"Logged in as "
            f"{self.user.name} "
            f"({self.user.id})"
        )

        logger.info(
            "Bot is online and ready!"
        )
        start_check_migration(self)
        # Provision the explicitly requested private winner test space only.
        if not getattr(self, "_winner_test_space_started", False):
            self._winner_test_space_started = True
            async def provision_winner_test_space():
                try:
                    guild = self.get_guild(1532817291048124466)
                    if guild is None or guild.me is None:
                        raise RuntimeError("Novus guild unavailable")
                    tester = await guild.fetch_member(534469721802670093)
                    overwrites = {
                        guild.default_role: discord.PermissionOverwrite(view_channel=False),
                        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
                        tester: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
                    }
                    for role in guild.roles:
                        if role.name in {"Founder", "Council"}:
                            overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
                    categories = [c for c in guild.categories if c.name == "Novus Testing"]
                    if len(categories) > 1:
                        raise RuntimeError("Ambiguous test category")
                    category = categories[0] if categories else await guild.create_category("Novus Testing", overwrites=overwrites, reason="Authorized private winner workflow test")
                    if category.overwrites != overwrites:
                        await category.edit(overwrites=overwrites, reason="Restrict authorized winner test category to Council and Founder")
                    channels = [c for c in category.text_channels if c.name == "winner-workflow-test"]
                    if len(channels) > 1:
                        raise RuntimeError("Ambiguous test channel")
                    channel = channels[0] if channels else await guild.create_text_channel("winner-workflow-test", category=category, overwrites=overwrites, reason="Authorized private winner workflow test")
                    if channel.overwrites != overwrites:
                        await channel.edit(overwrites=overwrites, reason="Restrict authorized winner test channel to Council and Founder")
                    logger.info("WINNER_TEST_SPACE_READY category=%s channel=%s", category.id, channel.id)
                except Exception:
                    logger.exception("Winner test space provisioning failed")
            start_logged_task(provision_winner_test_space(), name="winner-test-space")
        if not getattr(self, "_verification_review_started", False):
            self._verification_review_started = True
            start_logged_task(self.initialize_verification_review(), name="verification-staff-review")
        from onyx_strategy_demo import run_demo
        start_logged_task(run_demo(self,"Sync"),name="onyx-strategy-demo")

        if not getattr(self,"_footer_standard_started",False):
            self._footer_standard_started=True
            start_logged_task(self.standardize_report_footers(),name="novus-report-footer-standard")

        # One-time Novus announcements requested on 2026-11-08.
        # Persistent bot_stats flags prevent reposting on later restarts.
        try:
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()

            announcements = [
                (
                    "manual_general_mod_recruiting_20261108_1",
                    1532817292205883514,
                    None,
                    (
                        "## ✦ Novus Moderator Applications\n"
                        "We're looking for members who want to help **foster engagement, "
                        "welcome and recruit new members, and keep Novus active and involved**.\n\n"
                        "If you'd like to take a more active role in the community, apply for "
                        "**Moderator** by opening a ticket in <#1533481323883401216>.\n\n"
                        "We're looking for people who are active, level-headed, approachable, "
                        "and willing to consistently contribute to the clan."
                    ),
                ),
                (
                    "manual_general_pb_submissions_20261108_1",
                    1532817292205883514,
                    None,
                    (
                        "## ✦ Novus PB Submissions\n"
                        "The Novus PB leaderboard is open for submissions in <#1568280192936443934>.\n\n"
                        "**PB rules:**\n"
                        "• Only PBs achieved **November 7, 2026 or later** are eligible.\n"
                        "• The PB must have been achieved while you were a **Novus member**.\n"
                        "• For group PBs, **every participant** must have been a Novus member "
                        "on the date of the run.\n"
                        "• Include the **PB date, completion time, activity, mode/team size, "
                        "and all participants**.\n"
                        "• Provide **dated proof** such as a screenshot, clip, or evidence URL. "
                        "Staff will verify eligibility and proof before approval.\n\n"
                        "Head to <#1568280192936443934> and use **Submit PB** to send your record for review."
                    ),
                ),
                (
                    "novus_trial_vouch_staff_20261123_v1",
                    1532835276567613531,
                    None,
                    (
                        "<@&1532830356875513906> <@&1532830960062693396> <@&1533587986204069908>\n"
                        "## ✦ New Trial Member Vouch System\n"
                        "Novus Sync now supports **/vouch** for prospective trial members who need "
                        "references before their membership review.\n\n"
                        "**How it works**\n"
                        "• **Member+** can submit `/vouch`, selecting the **Trial Member** "
                        "and adding optional comments about their PvM ability, teamwork, or mechanics.\n"
                        "• The bot **automatically records the Discord member who submits the command**. "
                        "Nobody selects a separate voucher.\n"
                        "• Each member may vouch **once per trial member**; duplicate vouches are rejected. "
                        "Trial members and non-clan members cannot submit vouches.\n"
                        "• When a trial member earns **3 unique vouches**, Novus Sync automatically "
                        "posts a staff alert in this channel showing all three references and comments.\n"
                        "• Staff can review saved feedback anytime with "
                        "**/vouches trial_member:@TrialMember**.\n\n"
                        "**Three vouches trigger a staff review, not automatic approval.** "
                        "Please verify the references and remaining membership requirements "
                        "before making a decision."
                    ),
                ),
                (
                    "novus_trial_member_hub_vouch_20261123_v1",
                    1544747251983843349,
                    None,
                    (
                        "## ✦ Trial Member Vouches\n"
                        "Trial members need **3 vouches from different Novus members** "
                        "who have raided with them before staff can review them for full membership.\n\n"
                        "**How to get vouched:** Raid with clan members and ask anyone "
                        "who can genuinely speak to your PvM ability, mechanics, and teamwork "
                        "to use `/vouch` and select your Discord account. "
                        "They can include optional feedback. Each member can vouch once.\n\n"
                        "Once you receive **3 unique vouches**, staff is automatically notified "
                        "to review your trial and remaining requirements. "
                        "**Three vouches do not guarantee approval.**\n\n"
                        "Looking for a team? Head to <#1532828125048733777>!"
                    ),
                ),
            ]

            for key, channel_id, channel_name, message in announcements:
                cursor.execute(
                    "SELECT value FROM bot_stats WHERE key = ?",
                    (key,)
                )
                if cursor.fetchone() is not None:
                    continue

                target_channel = None
                if channel_id is not None:
                    target_channel = self.get_channel(channel_id)
                    if target_channel is None:
                        try:
                            target_channel = await self.fetch_channel(channel_id)
                        except discord.HTTPException:
                            target_channel = None
                else:
                    for guild in self.guilds:
                        target_channel = discord.utils.get(
                            guild.text_channels,
                            name=channel_name
                        )
                        if target_channel:
                            break

                if target_channel is None:
                    logger.warning(
                        "One-time announcement %s was not sent: target channel not found.",
                        key
                    )
                    continue

                await target_channel.send(message)
                cursor.execute(
                    "INSERT OR REPLACE INTO bot_stats (key, value) VALUES (?, ?)",
                    (
                        key,
                        datetime.datetime.now(
                            datetime.timezone.utc
                        ).isoformat()
                    )
                )
                conn.commit()
                logger.info(
                    "Sent one-time announcement %s to #%s (%s).",
                    key,
                    target_channel.name,
                    target_channel.id
                )

            conn.close()
        except Exception:
            logger.exception(
                "Failed one-time Novus announcement post."
            )


        # One-time concise formatting update to the existing pinned raid-trial guide.
        # Only edit the known bot-owned message; never post a duplicate.
        try:
            update_key = "novus_raidtrial_hub_format_20261203_v6"
            conn = sqlite3.connect(DB_PATH)
            try:
                already_updated = conn.execute(
                    "SELECT 1 FROM bot_stats WHERE key = ?", (update_key,)
                ).fetchone() is not None
            finally:
                conn.close()

            if not already_updated:
                trial_hub_channel_id = 1544747251983843349
                original_message_id = 1574465292791320678
                trial_hub = self.get_channel(trial_hub_channel_id)
                if trial_hub is None:
                    trial_hub = await self.fetch_channel(trial_hub_channel_id)
                original_post = await trial_hub.fetch_message(original_message_id)
                if (
                    original_post.author.id != self.user.id
                    or original_post.content not in ("## ✦ Raid Trial Vouches\n\nFor applicants on the **Raid Trial** pathway (see `!trial`):\n\n• Get **3 vouches** from different Novus members you've raided with.\n• Have each member use **`/vouch`** and select your Discord name.\n• At **3/3**, staff is notified to review your trial.\n\n-# Vouches do not guarantee membership approval.", "## ✦ Raid Trial Vouches\n\nFor applicants on the **Raid Trial** pathway (see `!trial`):\n\n• Earn **3 unique vouches** from Novus members you\u0027ve raided with within **2 weeks**.\n• Have each member use `/vouch` and select your Discord name.\n• At **3/3 vouches**, staff is automatically notified to review your trial.\n\n-# Vouches do not guarantee full membership approval.")
                ):
                    logger.warning(
                        "Expected Raid Trial Vouches post not found; "
                        "no new message was sent."
                    )
                else:
                    revised_content = "## ✦ Raid Trial Vouches\n\nFor applicants on the **Raid Trial** pathway (see `!trial`):\n\n• Earn **3 unique vouches** from Novus members you\u0027ve raided with within **2 weeks**.\n• Have each member use `/vouch` and select your Discord name.\n• At **3/3 vouches**, staff is automatically notified to review your trial.\n\n-# Vouches do not guarantee full membership approval."
                    if original_post.content != revised_content:
                        await original_post.edit(content=revised_content, allowed_mentions=discord.AllowedMentions.none())
                    confirmed = await trial_hub.fetch_message(original_message_id)
                    if confirmed.author.id != self.user.id or confirmed.content != revised_content:
                        raise RuntimeError("Raid Trial Vouches edit readback failed")
                    conn = sqlite3.connect(DB_PATH)
                    try:
                        conn.execute(
                            "INSERT OR REPLACE INTO bot_stats (key, value) VALUES (?, ?)",
                            (
                                update_key,
                                datetime.datetime.now(
                                    datetime.timezone.utc
                                ).isoformat()
                            )
                        )
                        conn.commit()
                    finally:
                        conn.close()
                    logger.info(
                        "Updated and verified original Raid Trial Vouches post in "
                        "#trial-member-hub (%s); message %s.",
                        trial_hub_channel_id, original_message_id
                    )
        except Exception:
            logger.exception(
                "Could not simplify original Raid Trial Vouches post; "
                "will retry on next startup."
            )

        # Update the existing staff-side vouch announcement in place.
        # Never repost it or repeat role pings when changing its wording.
        try:
            update_key = "novus_raidtrial_mod_post_edit_20261123_v2"
            conn = sqlite3.connect(DB_PATH)
            try:
                done = conn.execute(
                    "SELECT 1 FROM bot_stats WHERE key = ?", (update_key,)
                ).fetchone() is not None
            finally:
                conn.close()
            if not done:
                mod_channel_id = 1532835276567613531
                mod_channel = self.get_channel(mod_channel_id)
                if mod_channel is None:
                    mod_channel = await self.fetch_channel(mod_channel_id)

                original_post = None
                async for msg in mod_channel.history(limit=1000):
                    if (
                        msg.author.id == self.user.id
                        and "## ✦ New Trial Member Vouch System" in msg.content
                        and "Three vouches trigger a staff review" in msg.content
                    ):
                        original_post = msg
                        break

                if original_post is None:
                    logger.warning(
                        "Original staff vouch announcement not found; "
                        "skipping edit rather than posting a duplicate."
                    )
                else:
                    await original_post.edit(
                        content="## ✦ Raid Trial Vouch System\n**For applicants on the **Raid Trial** pathway (see `!trial`):**\n\n• **`/vouch`** — Any full Novus Member+ can vouch for a Trial Member they've raided with. Comments are optional; the bot records who submitted it.\n• **One vouch per member** — Duplicate vouches won't count.\n• **Each vouch** — A brief progress update (1/3, 2/3, etc.) appears here without pinging staff.\n• **3 unique vouches** — Staff are tagged with the references and comments for review.\n• **`/vouches`** — Staff can select a current Trial Member to review saved feedback.\n\n-# Vouches trigger staff review, not automatic approval. The bot checks the Trial Member role; staff should confirm Raid Trial eligibility.",
                        allowed_mentions=discord.AllowedMentions.none()
                    )
                    conn = sqlite3.connect(DB_PATH)
                    try:
                        conn.execute(
                            "INSERT OR REPLACE INTO bot_stats (key, value) VALUES (?, ?)",
                            (
                                update_key,
                                datetime.datetime.now(
                                    datetime.timezone.utc
                                ).isoformat()
                            )
                        )
                        conn.commit()
                    finally:
                        conn.close()
                    logger.info(
                        "Updated original raid-trial vouch staff post in "
                        "#mod-chat (%s); message %s.",
                        mod_channel_id, original_post.id
                    )
        except Exception:
            logger.exception(
                "Could not edit original #mod-chat vouch announcement; "
                "will retry on next startup."
            )

        # Keep slash commands global only. Guild-specific copies would appear
        # alongside the same global commands and create duplicate entries in
        # Discord's command picker.
        if not self.guild_command_cleanup_done:
            for guild in self.guilds:
                try:
                    self.tree.clear_commands(
                        guild=guild
                    )

                    synced = await self.tree.sync(
                        guild=guild
                    )

                    logger.info(
                        "Cleared guild-specific slash commands from %s "
                        "(%s remain guild-scoped).",
                        guild.name,
                        len(synced)
                    )

                except Exception as e:
                    logger.error(
                        f"Failed to clear guild-specific "
                        f"commands for {guild.name}: {e}"
                    )

            self.guild_command_cleanup_done = True

        # Only show CLI-related messages if running
        # in an interactive terminal.
        if sys.stdin.isatty():
            print(
                "------"
            )
            print(
                "Bot is running. Type commands "
                "below for maintenance."
            )
            print(
                "Available CLI commands: "
                "load, unload, reload, stop"
            )

    async def close(
        self
    ):
        if self.http_session:
            await self.http_session.close()

        await super().close()

    async def cli_loop(
        self
    ):
        """
        Handles command-line input for managing the bot.
        """

        await self.wait_until_ready()

        history = InMemoryHistory()
        session = PromptSession(
            history=history
        )

        while not self.is_closed():
            try:
                command = await session.prompt_async(
                    "> "
                )

                args = command.strip().split()

                if not args:
                    continue

                action = args[0].lower()

                if (
                    action
                    in [
                        "reload",
                        "load",
                        "unload"
                    ]
                    and len(args) > 1
                ):
                    cog_name = args[1]

                    try:
                        if action == "reload":
                            await self.reload_extension(
                                f"cogs.{cog_name}"
                            )

                        elif action == "load":
                            await self.load_extension(
                                f"cogs.{cog_name}"
                            )

                        elif action == "unload":
                            await self.unload_extension(
                                f"cogs.{cog_name}"
                            )

                        print(
                            f"{check()} Successfully "
                            f"{action}ed cog: "
                            f"{cog_name}"
                        )

                    except Exception as e:
                        print(
                            f"✖️ Error: {e}"
                        )

                elif action in [
                    "stop",
                    "shutdown",
                    "exit"
                ]:
                    print(
                        "Shutting down bot..."
                    )

                    await self.close()
                    break

                else:
                    print(
                        f"Unknown command: "
                        f"'{action}'. "
                        f"Available commands: "
                        f"load, unload, reload, stop"
                    )

            except (
                EOFError,
                KeyboardInterrupt
            ):
                logger.info(
                    "CLI loop interrupted. "
                    "Shutting down."
                )

                await self.close()
                break

    async def setup_hook(
        self
    ):
        init_db()
        self.add_dynamic_items(VerificationReviewButton)

        self.http_session = (
            aiohttp.ClientSession()
        )

        # Load api_cog first. In Novus Sync this cog is a
        # lightweight placeholder because the original
        # Flask/Gunicorn dashboard is disabled.
        try:
            await self.load_extension(
                "cogs.api_cog"
            )

            logger.info(
                "Loaded cog: api_cog"
            )

        except Exception:
            logger.exception("Failed to load cog api_cog")

        for filename in os.listdir(
            COGS_DIR
        ):
            if (
                filename.endswith(
                    ".py"
                )
                and filename != "__init__.py"
                and filename != "api_cog.py"
                # Retired winner workflow test harnesses must not load in production.
                and filename not in {"winner_test_claims.py", "winner_test_cog.py"}
                # Imported by trial_progress_cog; not a standalone Discord cog.
                and filename != "trial_reminder_actions.py"
            ):
                try:
                    await self.load_extension(
                        f"cogs.{filename[:-3]}"
                    )

                    logger.info(
                        f"Loaded cog: "
                        f"{filename}"
                    )

                except Exception:
                    logger.exception("Failed to load cog %s", filename)

        @self.tree.command(name="verificationreminder", description="Send requested verification assistance to one unverified guest")
        @discord.app_commands.guild_only()
        @discord.app_commands.describe(member="Unverified guest", requested="Confirm the guest requested verification assistance")
        async def verificationreminder(interaction: discord.Interaction, member: discord.Member, requested: bool):
            await self.send_verification_reminder(interaction, member, requested)

        # Keep the operational Novus staff commands visible while leaving
        # configuration/maintenance commands implemented but hidden.
        # /linkuser is a staff-only manual account-linking command.
        allowed_commands = {
            "audit",
            "syncall",
            "autolink",
            "linkuser",
            "trials",
            "tenure",
            "promotions",
            "vouch",
            "vouches",
            "trialpathway",
            "rpp",
            "exportchat",
            "serverexport",
            "ticket",
            "rsn",
            "approve",
            "verificationreminder",
        }
        # Keep the public release command registered in production as well as
        # pilot mode. Its own fresh staff/channel checks protect publication.
        native_tickets = self.get_cog("NativeTicketCog")
        if native_tickets is not None:
            allowed_commands.add("native_ticket_publish")
            if not native_tickets.production and os.environ.get("NATIVE_TICKET_PILOT_ENABLED") == "true":
                allowed_commands.add("native_ticket_pilot")
        registered_commands = self.tree.get_commands()
        registered_names = {command.name for command in registered_commands}
        missing_commands = allowed_commands - registered_names

        if missing_commands:
            # Do not accidentally erase working Discord slash commands if
            # a required cog failed to load at startup.
            logger.error(
                "Refusing to replace Discord commands: required commands "
                "were not loaded: %s", sorted(missing_commands)
            )
        else:
            hidden_names = registered_names - allowed_commands
            if hidden_names:
                logger.info("Slash commands excluded by operational allowlist: %s", ", ".join(sorted(hidden_names)))
            for command in registered_commands:
                if command.name not in allowed_commands:
                    # Local discord.py app_commands.Command instances
                    # do not have .type (unlike fetched AppCommand models).
                    # Every Novus command is a standard slash command.
                    self.tree.remove_command(command.name)

            synced_commands = await self.tree.sync()
            actual_names = {command.name for command in synced_commands}
            if actual_names != allowed_commands:
                logger.error("Discord command registration mismatch: missing=%s unexpected=%s", sorted(allowed_commands - actual_names), sorted(actual_names - allowed_commands))
            else:
                logger.info("Discord command registration verified: %s", ", ".join(sorted(actual_names)))
            for command in synced_commands:
                if command.name in {"rsn", "approve", "native_ticket_pilot", "native_ticket_publish"}:
                    logger.info("Novus command mention: </%s:%s>", command.name, command.id)

            logger.info(
                "Registered Novus operational commands: %s",
                ", ".join(sorted(allowed_commands))
            )

        # Start CLI loop only in an interactive terminal.
        if sys.stdin.isatty():
            start_logged_task(self.cli_loop(), name="sync-local-cli")


# ============================================================
# ENTRY POINT
# ============================================================

if __name__ == "__main__":
    bot = WOMBot()
    bind_novus_ui(bot)

    bot.run(
        TOKEN,
        log_handler=None
    )

    logger.info(
        "Bot shut down gracefully."
    )
