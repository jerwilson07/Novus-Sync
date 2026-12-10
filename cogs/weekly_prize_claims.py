"""Opt-in BOTW/ROTW winner DMs and private prize claim channels.

Uses the existing persistent WOM-ID links in Novus Sync. Never transfers prizes.
"""
import asyncio
import datetime as dt
import logging
import os
import re
import sqlite3

import aiohttp
import discord
from discord.ext import commands, tasks
from common import has_novus_member_role
from novus_roles import STAFF_IDS
from cogs.trial_reminder_actions import private_ticket

log = logging.getLogger(__name__)
GUILD = 1532817291048124466
GROUP = 25802
CATEGORY = 1532957347507601419
API = "https://api.wiseoldman.net/v2"
BASE = "https://wiseoldman.net/competitions/"
UTC = dt.timezone.utc
CUTOFF = dt.datetime(2026, 12, 10, tzinfo=UTC)
DB = "wom_multi.db"


def flag(name):
    return os.getenv(name, "").lower() == "true"

def parse_time(value):
    t = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("Missing timezone")
    return t.astimezone(UTC)

def kind(row):
    if row.get("groupId") != GROUP or row.get("type") != "classic":
        return None
    title = row.get("title", "")
    a = bool(re.search(r"\b(?:BOTW|boss of the week)\b", title, re.I))
    b = bool(re.search(r"\b(?:ROTW|raid of the week)\b", title, re.I))
    return ("BOTW" if a else "ROTW") if a != b else None

def winning_player(row):
    """Use WOM's ranked metric, including the combined total for multi-metric raids."""
    metrics = row.get("metrics") or [{"metric": row.get("metric")}]
    names = [m["metric"] for m in metrics]
    if not names or any(not isinstance(m, str) or not m for m in names):
        raise ValueError("Missing competition metrics")
    ranked = "total" if len(names) > 1 else names[0]
    parts = row["participations"]
    if not isinstance(parts, list) or len(parts) != row["participantCount"]:
        raise ValueError("Incomplete standings")
    result = []
    for p in parts:
        values = [d["values"]["gained"] for d in p["deltas"] if d["metric"] == ranked]
        if len(values) != 1 or type(values[0]) not in (int, float):
            raise ValueError("Unverified participant gain")
        gain = values[0]
        if gain > 0:
            if not float(gain).is_integer():
                raise ValueError("Non-integral KC")
            player = p["player"]
            if player["id"] != p["playerId"]:
                raise ValueError("Mismatched WOM player")
            result.append((int(gain), int(player["id"]), str(player.get("displayName") or player["username"])))
    result.sort(reverse=True)
    if not result or (len(result) > 1 and result[0][0] == result[1][0]):
        return None
    return result[0]

def initialize():
    with sqlite3.connect(DB, timeout=15) as c:
        c.execute("""CREATE TABLE IF NOT EXISTS weekly_prize_claims (
            competition_id INTEGER PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL,
            end_at TEXT NOT NULL, player_id INTEGER NOT NULL, rsn TEXT NOT NULL,
            gain INTEGER NOT NULL, discord_id INTEGER NOT NULL, observed_at TEXT NOT NULL,
            dm_state TEXT NOT NULL DEFAULT 'pending', ticket_state TEXT NOT NULL DEFAULT 'none',
            ticket_id INTEGER
        )""")

def linked_discord_id(player_id):
    with sqlite3.connect(DB, timeout=15) as c:
        rows = c.execute("""SELECT discord_id FROM links WHERE guild_id=? AND wom_id=?
                    UNION SELECT discord_id FROM alt_links WHERE guild_id=? AND wom_id=?""",
                    (GUILD, player_id, GUILD, player_id)).fetchall()
    return int(rows[0][0]) if len(rows) == 1 else None

def claim_row(cid):
    with sqlite3.connect(DB, timeout=15) as c:
        c.row_factory = sqlite3.Row
        return c.execute("SELECT * FROM weekly_prize_claims WHERE competition_id=?", (cid,)).fetchone()

def update_state(cid, column, old, new):
    if column not in ("dm_state", "ticket_state"):
        raise ValueError("Invalid state column")
    with sqlite3.connect(DB, timeout=15) as c:
        return c.execute(f"UPDATE weekly_prize_claims SET {column}=? WHERE competition_id=? AND {column}=?",
                         (new, cid, old)).rowcount == 1

def save_observation(cid, category, title, end, winner, discord_id, now):
    gain, pid, rsn = winner
    with sqlite3.connect(DB, timeout=15) as c:
        existing = c.execute("SELECT dm_state, player_id, gain, discord_id, end_at, kind FROM weekly_prize_claims WHERE competition_id=?", (cid,)).fetchone()
        if existing is None:
            c.execute("""INSERT INTO weekly_prize_claims
                (competition_id,kind,title,end_at,player_id,rsn,gain,discord_id,observed_at)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (cid,category,title,end.isoformat(),pid,rsn,gain,discord_id,now.isoformat()))
            return False
        if existing[0] != "pending":
            return False
        if tuple(existing[1:]) != (pid,gain,discord_id,end.isoformat(),category):
            c.execute("""UPDATE weekly_prize_claims SET kind=?,title=?,end_at=?,player_id=?,rsn=?,
                      gain=?,discord_id=?,observed_at=? WHERE competition_id=? AND dm_state='pending'""",
                      (category,title,end.isoformat(),pid,rsn,gain,discord_id,now.isoformat(),cid))
            return False
    return True

class ClaimButton(discord.ui.DynamicItem[discord.ui.Button], template=r"novus:weeklyclaim:(?P<cid>[1-9]\d*)"):
    def __init__(self, cid):
        self.cid = int(cid)
        super().__init__(discord.ui.Button(label="Claim Winnings", style=discord.ButtonStyle.success,
                         custom_id=f"novus:weeklyclaim:{self.cid}"))
    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["cid"])
    async def callback(self, interaction):
        cog = interaction.client.get_cog("WeeklyPrizeClaims")
        if cog is None:
            await interaction.response.send_message("Prize claim is unavailable. Please contact staff.", ephemeral=True)
            return
        await cog.claim(interaction, self.cid)

class WeeklyPrizeClaims(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()

    async def cog_load(self):
        if not flag("WOM_WINNER_CLAIMS_ENABLED"):
            return
        if not os.getenv("NOVUS_DATA_DIR"):
            log.error("Weekly prize claims require persistent NOVUS_DATA_DIR; disabled")
            return
        initialize()
        self.bot.add_dynamic_items(ClaimButton)
        self.scan.start()

    def cog_unload(self):
        self.scan.cancel()
        self.bot.remove_dynamic_items(ClaimButton)

    async def get(self, path, params=None):
        headers = {}
        if os.getenv("WOM_API_KEY"):
            headers["x-api-key"] = os.environ["WOM_API_KEY"]
        async with self.bot.http_session.get(API+path, params=params, headers=headers,
                                             timeout=aiohttp.ClientTimeout(total=30)) as response:
            response.raise_for_status()
            return await response.json()

    async def review_competition(self, guild, row, now):
        category = kind(row)
        if not category:
            return
        end = parse_time(row["endsAt"])
        if end < CUTOFF or end > now or now-end > dt.timedelta(days=3):
            return
        cid = int(row["id"])
        prior = claim_row(cid)
        if prior and prior["dm_state"] != "pending":
            return
        if now-end < dt.timedelta(minutes=30):
            return
        detail = await self.get(f"/competitions/{cid}")
        if detail["id"] != cid or kind(detail) != category or parse_time(detail["endsAt"]) != end:
            raise ValueError("Competition detail did not match list")
        winner = winning_player(detail)
        if winner is None:
            log.warning("Weekly prize competition=%s tied or no positive gains; staff review", cid)
            return
        gain, pid, rsn = winner
        discord_id = linked_discord_id(pid)
        if discord_id is None:
            log.warning("Weekly prize competition=%s no unique verified Discord link; staff review", cid)
            return
        member = await guild.fetch_member(discord_id)
        if member.bot or not has_novus_member_role(member):
            log.warning("Weekly prize competition=%s member eligibility unverified; staff review", cid)
            return
        stable = save_observation(cid,category,detail["title"],end,winner,discord_id,now)
        if not stable:
            return
        saved = claim_row(cid)
        if now-parse_time(saved["observed_at"]) < dt.timedelta(minutes=15):
            return
        if not flag("WOM_WINNER_CLAIMS_WRITE"):
            log.info("Weekly prize dry-run: competition=%s kind=%s unique winner linked; DM eligible", cid, category)
            return
        # Mark before delivery. Ambiguous send failures require staff review rather
        # than repeating a congratulatory DM automatically.
        if not update_state(cid,"dm_state","pending","sending"):
            return
        title = "Boss of the Week" if category == "BOTW" else "Raid of the Week"
        embed = discord.Embed(title=f"Congratulations, {rsn}!", color=0xC5A059,
            description=f"You won **{title}**!\n\n**{detail['title']}**\n**{gain:,} KC gained**\n\n"
                        "Claim your winnings below. Staff will assist with your prize and next week's selection.")
        embed.add_field(name="Leaderboard",value=f"[Wise Old Man]({BASE}{cid})",inline=False)
        view = discord.ui.View(timeout=None)
        view.add_item(ClaimButton(cid))
        try:
            await member.send(embed=embed,view=view,allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            update_state(cid,"dm_state","sending","review")
            log.exception("Weekly prize DM not confirmed competition=%s; staff review",cid)
        else:
            update_state(cid,"dm_state","sending","sent")
            log.info("Weekly prize DM sent competition=%s",cid)

    @tasks.loop(minutes=15)
    async def scan(self):
        async with self.lock:
            try:
                guild = self.bot.get_guild(GUILD)
                if guild is None:
                    return
                now = dt.datetime.now(UTC)
                # Fetch recent competitions only; no retroactive award of historical prizes.
                rows = await self.get(f"/groups/{GROUP}/competitions", {"limit":50,"offset":0})
                if not isinstance(rows,list):
                    raise ValueError("Unexpected competition list")
                for row in rows:
                    try:
                        await self.review_competition(guild,row,now)
                    except Exception:
                        log.exception("Weekly prize review failed competition=%s",row.get("id"))
            except Exception:
                log.exception("Weekly prize scan failed; retry next interval")

    @scan.before_loop
    async def before_scan(self):
        await self.bot.wait_until_ready()

    async def claim(self, interaction, cid):
        await interaction.response.defer(ephemeral=True)
        async with self.lock:
            row = claim_row(cid)
            if not flag("WOM_WINNER_CLAIMS_ENABLED") or not flag("WOM_WINNER_CLAIMS_WRITE") or row is None or row["discord_id"] != interaction.user.id or row["dm_state"] not in ("sending","sent"):
                await interaction.followup.send("This prize claim is unavailable or does not belong to you.",ephemeral=True)
                return
            if row["ticket_state"] != "none":
                link = f"https://discord.com/channels/{GUILD}/{row['ticket_id']}" if row["ticket_id"] else ""
                await interaction.followup.send("A claim is already recorded. "+(link or "Contact staff if you need help."),ephemeral=True)
                return
            guild = self.bot.get_guild(GUILD)
            if guild is None:
                await interaction.followup.send("Server unavailable. Please contact staff.",ephemeral=True)
                return
            category = await guild.fetch_channel(CATEGORY)
            if not isinstance(category,discord.CategoryChannel) or category.guild.id != GUILD:
                await interaction.followup.send("Ticket category unavailable. Please contact staff.",ephemeral=True)
                return
            member = await guild.fetch_member(interaction.user.id)
            if not has_novus_member_role(member) or linked_discord_id(row["player_id"]) != member.id:
                await interaction.followup.send("Your clan membership or account link needs staff verification.",ephemeral=True)
                return
            me = guild.me
            # Reuse the canonical staff policy from existing general tickets.
            staff = [guild.get_role(rid) for rid in STAFF_IDS]
            if me is None or any(role is None for role in staff) or not category.permissions_for(me).manage_channels:
                await interaction.followup.send("Ticket permissions need staff verification. Please contact staff.",ephemeral=True)
                log.warning("Weekly prize ticket preflight failed competition=%s",cid)
                return
            perms = {guild.default_role: discord.PermissionOverwrite(view_channel=False),
                     member:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,attach_files=True),
                     me:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,manage_channels=True,attach_files=True,embed_links=True)}
            for role in staff:
                perms[role] = discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,attach_files=True,embed_links=True)
            marker = f"NOVUS_WEEKLY_CLAIM:{cid}:{member.id}"
            existing = [ch for ch in category.text_channels if ch.topic == marker]
            if existing:
                log.warning("Unrecorded weekly claim channel competition=%s; staff review",cid)
                await interaction.followup.send("An existing claim needs staff review. Please contact staff.",ephemeral=True)
                return
            if not update_state(cid,"ticket_state","none","creating"):
                await interaction.followup.send("A claim is already in progress.",ephemeral=True)
                return
            try:
                slug = re.sub(r"[^a-z0-9-]","-",row["rsn"].lower()).strip("-") or str(member.id)
                channel = await guild.create_text_channel(f"{row['kind'].lower()}-claim-{slug}"[:100],
                    category=category,overwrites=perms,topic=marker,reason=f"Competition prize claim {cid}")
                channel = await guild.fetch_channel(channel.id)
                if not private_ticket(channel, member):
                    log.error("Weekly prize ticket privacy verification failed competition=%s channel=%s", cid, channel.id)
                    raise RuntimeError("Claim channel privacy not verified")
                with sqlite3.connect(DB,timeout=15) as c:
                    c.execute("UPDATE weekly_prize_claims SET ticket_state='created',ticket_id=? WHERE competition_id=?",
                              (channel.id,cid))
                embed = discord.Embed(title="Competition Winnings",color=0xC5A059,
                    description=f"**Winner:** {member.mention}\n**Competition:** {row['title']}\n"
                                f"**Placement:** 1st\n**KC gained:** {row['gain']:,}\n\n"
                                "Staff will assist you with collecting your winnings.")
                embed.add_field(name="Leaderboard",value=f"[Wise Old Man]({BASE}{cid})",inline=False)
                await channel.send(embed=embed,allowed_mentions=discord.AllowedMentions.none())
                await interaction.followup.send(f"Your winnings ticket: {channel.mention}",ephemeral=True)
            except Exception:
                log.exception("Weekly prize ticket creation incomplete competition=%s; staff review",cid)
                await interaction.followup.send("Your claim may have been created. Please contact staff rather than opening another.",ephemeral=True)

async def setup(bot):
    await bot.add_cog(WeeklyPrizeClaims(bot))
