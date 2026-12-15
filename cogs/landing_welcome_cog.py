"""Compact Novus welcome cards. Preview is a one-shot, separate from live joins."""
import asyncio
import io
import logging
import os
import sqlite3
from pathlib import Path

import discord
from discord.ext import commands
from PIL import Image, ImageDraw, ImageFont, ImageOps
import matplotlib
import requests

from novus_roles import GUILD_ID
from novus_artwork import ARTWORK_URLS, asset_for

log = logging.getLogger("WOMBot")
CYAN = "#00A8E1"
GOLD = "#D2AA7A"
NAVY = "#111314"
TEST_CHANNEL_ID = 1580675660811206837
TEST_KEY = "landing-welcome-preview-vecs-20261213-v1"
DB = os.path.join(os.environ.get("NOVUS_DATA_DIR") or ".", "wom_multi.db")
WELCOME_LINES = (
    "Hey {mention}, welcome to **Novus**! The grind just got a little less lonely.",
    "Welcome to **Novus**, {mention}! May your drops be purple and your deaths be deductible.",
    "Hey {mention}, welcome to **Novus**! You've unlocked a new teleport: good company.",
    "Welcome aboard, {mention}! **Novus** is now officially part of your grind.",
    "Hey {mention}, welcome to **Novus**! Good luck on the drops. The spoon is not included.",
    "Welcome to **Novus**, {mention}! One more reason to log in instead of logging out.",
    "Hey {mention}, welcome to **Novus**! The only thing we can't fix is your RNG.",
    "Welcome to **Novus**, {mention}! New clan, same questionable sleep schedule.",
)


def welcome_text(index, mention):
    return WELCOME_LINES[index % len(WELCOME_LINES)].format(mention=mention)


def font(filename, size):
    directory = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
    return ImageFont.truetype(str(directory / filename), size)


def official_welcome_icon():
    """Load the approved permanent Novus artwork, never the seasonal guild icon."""
    local = asset_for("icon")
    if local is not None:
        data = local.read_bytes()
    else:
        response = requests.get(ARTWORK_URLS["icon"], timeout=15)
        response.raise_for_status()
        data = response.content
    if not data or len(data) > 10 * 1024 * 1024:
        raise ValueError("Invalid official Novus artwork size")
    with Image.open(io.BytesIO(data)) as image:
        image.verify()
    return data


def render_card(icon_bytes, display_name, member_count, avatar_bytes=None):
    """Render the approved official Novus artwork, not an AI-redrawn mark."""
    # Two-times sampling keeps the thin border and text crisp at 600x240.
    w, h = 1200, 480
    im = Image.new("RGB", (w, h), NAVY)
    d = ImageDraw.Draw(im)
    for y in range(h):
        t = y / (h - 1)
        d.line((0, y, w, y), fill=(int(30-13*t), int(32-13*t), int(35-15*t)))
    d.rounded_rectangle((12, 12, w-13, h-13), radius=28, outline=GOLD, width=2)
    d.line((350, 70, 350, 410), fill="#675739", width=2)
    # Preserve the official artwork in a softly rounded square; use its first frame.
    with Image.open(io.BytesIO(icon_bytes)) as source:
        icon = ImageOps.fit(source.convert("RGBA"), (256, 256), method=Image.Resampling.LANCZOS)
    mask = Image.new("L", icon.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, 255, 255), radius=20, fill=255)
    im.paste(icon, (47, 112), mask)
    # Center the entire identity row (avatar + measured name + fixed gap)
    # on the same axis as the heading, rule, count, and bottom accent.
    left, right = 400, 1138
    center = (left + right) // 2
    heading_y, identity_y, count_y = 96, 240, 384
    d.text((center, heading_y), "WELCOME", font=font("DejaVuSerif.ttf", 51),
           fill=GOLD, anchor="mm")
    d.line((left, 150, right, 150), fill="#28566C", width=2)
    name = " ".join(str(display_name).split()) or "New member"
    avatar_size, gap = 144, 32
    avatar_space = avatar_size + gap if avatar_bytes is not None else 0
    name_width = right - left - avatar_space
    size = 68
    name_font = font("DejaVuSans-Bold.ttf", size)
    while d.textlength(name, font=name_font) > name_width and size > 30:
        size -= 2
        name_font = font("DejaVuSans-Bold.ttf", size)
    while d.textlength(name, font=name_font) > name_width and len(name) > 1:
        name = name[:-2].rstrip() + "…" if not name.endswith("…") else name[:-2] + "…"
    text_width = d.textlength(name, font=name_font)
    group_left = round(center - (text_width + avatar_space) / 2)
    if avatar_bytes is not None:
        with Image.open(io.BytesIO(avatar_bytes)) as source:
            avatar = ImageOps.fit(source.convert("RGBA"), (avatar_size, avatar_size), method=Image.Resampling.LANCZOS)
        avatar_mask = Image.new("L", avatar.size, 0)
        ImageDraw.Draw(avatar_mask).ellipse((0, 0, avatar_size-1, avatar_size-1), fill=255)
        top = identity_y - avatar_size // 2
        d.ellipse((group_left-5, top-5, group_left+avatar_size+4, top+avatar_size+4), outline=CYAN, width=3)
        im.paste(avatar, (group_left, top), avatar_mask)
    d.text((group_left + avatar_space + text_width / 2, identity_y), name,
           font=name_font, fill="#F0F5FA", anchor="mm")
    label = f"SERVER MEMBER #{member_count:,}" if isinstance(member_count, int) else "NEW SERVER MEMBER"
    d.text((center, count_y), label, font=font("DejaVuSans.ttf", 30),
           fill="#A8B9CA", anchor="mm")
    d.line((center-62, 428, center+62, 428), fill=CYAN, width=3)
    out = io.BytesIO()
    im.resize((600, 240), Image.Resampling.LANCZOS).save(out, format="PNG", optimize=True)
    out.seek(0)
    return out


def reserve(key, scope):
    """Persist reservation before a send: retries cannot produce duplicate pings."""
    with sqlite3.connect(DB, timeout=15) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS native_welcome_deliveries (delivery_key TEXT PRIMARY KEY, scope TEXT NOT NULL, seq INTEGER NOT NULL, message_id INTEGER)")
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM native_welcome_deliveries WHERE delivery_key=?", (key,)).fetchone():
            return None
        seq = conn.execute("SELECT COALESCE(MAX(seq),-1)+1 FROM native_welcome_deliveries WHERE scope=?", (scope,)).fetchone()[0]
        conn.execute("INSERT INTO native_welcome_deliveries VALUES (?,?,?,NULL)", (key, scope, seq))
        return seq


def record(key, message_id):
    with sqlite3.connect(DB, timeout=15) as conn:
        conn.execute("UPDATE native_welcome_deliveries SET message_id=? WHERE delivery_key=?", (message_id, key))


def is_vecs(member):
    return not member.bot and (
        member.name.casefold() == "vecs" or member.display_name.split("|", 1)[0].strip().casefold() == "vecs"
    )


class LandingWelcome(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.preview_attempted = False
        self.lock = asyncio.Lock()

    async def send_card(self, channel, member, *, key, scope, name=None):
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD_ID:
            raise ValueError("Welcome destination mismatch")
        if member.guild.id != GUILD_ID or member.bot:
            raise ValueError("Welcome member mismatch")
        me = channel.guild.me or await channel.guild.fetch_member(self.bot.user.id)
        perms = channel.permissions_for(me)
        if not (perms.view_channel and perms.send_messages and perms.attach_files and perms.embed_links):
            raise ValueError("Welcome destination missing permissions")
        async with self.lock:
            icon = await asyncio.to_thread(official_welcome_icon)
            log.info("Novus welcome artwork source=official_asset")
            # Refresh the guild member so an assigned nickname is used if present.
            # Discord's display_name handles the global-name/username fallback.
            fresh_member = await channel.guild.fetch_member(member.id)
            if fresh_member.id != member.id or fresh_member.guild.id != GUILD_ID or fresh_member.bot:
                raise ValueError("Welcome display-name identity mismatch")
            avatar = await fresh_member.display_avatar.with_format("png").with_size(256).read()
            card = await asyncio.to_thread(render_card, icon, name or fresh_member.display_name, channel.guild.member_count, avatar)
            seq = reserve(key, scope)
            filename = "novus-welcome-v5.png"
            if seq is None:
                if scope != "preview":
                    return
                with sqlite3.connect(DB, timeout=15) as conn:
                    prior = conn.execute("SELECT message_id FROM native_welcome_deliveries WHERE delivery_key=?", (key,)).fetchone()
                if not prior or not prior[0]:
                    return
                message = await channel.fetch_message(prior[0])
                if message.author.id != self.bot.user.id or member.mention not in message.content:
                    raise ValueError("Welcome preview identity mismatch")
                if any(a.filename == filename for a in message.attachments) and not message.embeds:
                    return
                await message.edit(embeds=[], attachments=[discord.File(card, filename=filename)],
                                   allowed_mentions=discord.AllowedMentions.none())
                log.info("Novus welcome preview refreshed channel=%s message=%s", channel.id, message.id)
                return
            file = discord.File(card, filename=filename)
            message = await channel.send(
                content=welcome_text(seq, member.mention), file=file,
                allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False, replied_user=False),
            )
            record(key, message.id)
            log.info("Novus welcome %s posted channel=%s message=%s member=%s", scope, channel.id, message.id, member.id)

    async def verify_live_destination(self, guild):
        """Validate the landing pad before suppressing only Discord's duplicate joins."""
        channel_id = int(os.environ.get("NOVUS_LANDING_WELCOME_CHANNEL_ID", "0"))
        if channel_id != 1532824813016580266:
            raise ValueError("Live welcome destination is not the approved landing pad")
        channel = await guild.fetch_channel(channel_id)
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD_ID or channel.id != channel_id:
            raise ValueError("Live welcome destination mismatch")
        me = guild.me or await guild.fetch_member(self.bot.user.id)
        perms = channel.permissions_for(me)
        if not (perms.view_channel and perms.send_messages and perms.attach_files and perms.embed_links):
            raise ValueError("Live welcome destination missing permissions")
        fresh = await self.bot.fetch_guild(GUILD_ID)
        if fresh.id != GUILD_ID:
            raise ValueError("Current Novus guild identity mismatch")
        await asyncio.to_thread(official_welcome_icon)
        system_channel = guild.system_channel
        if system_channel is not None and system_channel.id == channel.id:
            flags = fresh.system_channel_flags
            if flags.join_notifications or flags.join_notification_replies:
                if not me.guild_permissions.manage_guild:
                    log.warning("Novus live welcome enabled but native join notices require Manage Server to disable")
                else:
                    flags.join_notifications = False
                    flags.join_notification_replies = False
                    await guild.edit(system_channel_flags=flags, reason="Replace duplicate landing-pad join notices with approved Novus welcome cards")
                    confirmed = await self.bot.fetch_guild(GUILD_ID)
                    if confirmed.system_channel_flags.join_notifications or confirmed.system_channel_flags.join_notification_replies:
                        raise RuntimeError("Native welcome suppression readback failed")
                    log.info("Novus native join notices and sticker prompts disabled; other system flags preserved")
            else:
                log.info("Novus native join notices and sticker prompts already disabled")
        else:
            log.info("Novus native join settings left unchanged: system channel is not landing-pad")
        log.info("Novus live welcome ready channel=%s artwork=official_asset rotation=%s", channel.id, len(WELCOME_LINES))

    @commands.Cog.listener()
    async def on_ready(self):
        if self.preview_attempted:
            return
        self.preview_attempted = True
        try:
            guild = self.bot.get_guild(GUILD_ID)
            if guild is None:
                return
            if os.environ.get("NOVUS_LANDING_WELCOME_LIVE", "").lower() in ("1", "true"):
                await self.verify_live_destination(guild)
                return
            channel = await guild.fetch_channel(TEST_CHANNEL_ID)
            if channel.id != TEST_CHANNEL_ID or channel.guild.id != GUILD_ID:
                raise ValueError("Welcome preview destination mismatch")
            members = {m.id: m for m in guild.members if is_vecs(m)}
            # Cache may be partial; use the guild gateway lookup as well.
            for m in await guild.query_members(query="Vecs", limit=100, cache=True):
                if is_vecs(m):
                    members[m.id] = m
            if len(members) != 1:
                raise ValueError(f"Vecs preview identity not unique (matches={len(members)})")
            member = next(iter(members.values()))
            await self.send_card(channel, member, key=TEST_KEY, scope="preview", name="Vecs")
        except Exception:
            log.exception("Novus welcome preview withheld or delivery uncertain")

    @commands.Cog.listener()
    async def on_member_join(self, member):
        # Separate explicit activation; the authorized preview never turns this on.
        if os.environ.get("NOVUS_LANDING_WELCOME_LIVE", "").lower() not in ("1", "true"):
            return
        if member.guild.id != GUILD_ID or member.bot or member.joined_at is None:
            return
        try:
            channel_id = int(os.environ.get("NOVUS_LANDING_WELCOME_CHANNEL_ID", "0"))
            if channel_id != 1532824813016580266:
                raise ValueError("Live welcome destination not configured")
            channel = await member.guild.fetch_channel(channel_id)
            if channel.id != channel_id:
                raise ValueError("Live welcome destination mismatch")
            key = f"join:{member.id}:{member.joined_at.isoformat()}"
            await self.send_card(channel, member, key=key, scope="live")
        except Exception:
            log.exception("Novus live welcome withheld or delivery uncertain")


async def setup(bot):
    await bot.add_cog(LandingWelcome(bot))
