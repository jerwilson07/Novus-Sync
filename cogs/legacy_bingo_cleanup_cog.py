"""One-time retirement of the explicitly approved old Bingo channels."""
import asyncio
import logging

import discord
from discord.ext import commands
from novus_channels import GUILD_ID
from cogs.council_server_cleanup_cog import SYNC, done, finish

log = logging.getLogger("WOMBot")
VERSION = "legacy-bingo-channel-retirement-20261214-v1"
REASON = "Retire old Novus Bingo setup at owner's request"
BINGO_CATEGORY = 1577114838679818453
STAFF_CATEGORY = 1532825689299091697
TARGETS = {
    1577114846615310481: ("team-onyx-board", 0, BINGO_CATEGORY),
    1577114844308447293: ("team-onyx-chat", 0, BINGO_CATEGORY),
    1567971718260326621: ("🎲│bingo-planning", 0, STAFF_CATEGORY),
    BINGO_CATEGORY: ("bingo 2027", 4, None),
}


def validate_inventory(raw):
    """Fail closed on renamed, moved, retyped or unexpected category children."""
    channels = {}
    for item in raw:
        ident = int(item["id"])
        if ident in channels:
            raise ValueError("Duplicate channel ID")
        channels[ident] = item
    for ident, item in channels.items():
        parent = int(item["parent_id"]) if item.get("parent_id") else None
        if parent == BINGO_CATEGORY and ident not in TARGETS:
            raise ValueError("Unrecognized child in old Bingo category")
        if ident not in TARGETS:
            continue
        name, kind, expected_parent = TARGETS[ident]
        if (item["name"].casefold() != name or item["type"] != kind
                or parent != expected_parent):
            raise ValueError("Bingo channel identity changed: %s name=%r type=%r parent=%r" % (ident, item["name"], item["type"], parent))
    return channels


def overwrite_identity(item):
    """Compare actual permission masks, not Discord's array ordering."""
    return sorted((int(ow["id"]), int(ow["type"]), int(ow["allow"]), int(ow["deny"]))
                  for ow in (item.get("permission_overwrites") or []))


async def inventory(guild):
    return validate_inventory(await guild._state.http.get_all_guild_channels(guild.id))


class LegacyBingoCleanup(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()

    @commands.Cog.listener()
    async def on_ready(self):
        async with self.lock:
            if not self.bot.user or self.bot.user.id != SYNC:
                return
            if await asyncio.to_thread(done, VERSION):
                return
            guild = self.bot.get_guild(GUILD_ID)
            if not guild or not guild.me or not guild.me.guild_permissions.administrator:
                return
            try:
                await self.retire(guild)
            except Exception:
                log.exception("Legacy Bingo channel cleanup stopped; no completion receipt")

    async def retire(self, guild):
        before = await inventory(guild)
        removed = []
        for ident in TARGETS:
            live = await inventory(guild)
            if ident not in live:
                continue
            if ident == BINGO_CATEGORY and any(
                int(item.get("parent_id") or 0) == BINGO_CATEGORY for item in live.values()
            ):
                raise ValueError("Old Bingo category is not empty")
            channel = await guild.fetch_channel(ident)
            name, kind, parent = TARGETS[ident]
            expected_type = discord.CategoryChannel if kind == 4 else discord.TextChannel
            if (not isinstance(channel, expected_type) or channel.guild.id != GUILD_ID
                    or channel.name.casefold() != name or getattr(channel, "category_id", None) != parent):
                raise ValueError("Bingo channel readback mismatch")
            await channel.delete(reason=REASON)
            if ident in await inventory(guild):
                raise ValueError("Bingo deletion not confirmed")
            removed.append(ident)
        after = await inventory(guild)
        if set(TARGETS) & set(after):
            raise ValueError("Bingo retirement incomplete")
        # No edits to shared staff categories, roles or surviving channel overwrites.
        changed = [ident for ident in (set(before) & set(after)) - set(TARGETS)
                   if overwrite_identity(before[ident]) != overwrite_identity(after[ident])]
        if changed:
            log.warning("Legacy Bingo targets absent; concurrent overwrite changes on channel IDs %s", sorted(changed))
            raise ValueError("Unrelated channel overwrite changed concurrently")
        # When all targets were already absent, this verifies current inventory only;
        # it does not establish whether overwrites changed during an earlier attempt.
        await asyncio.to_thread(finish, VERSION)
        log.info("Legacy Bingo retirement verified removed=%s already_absent=%s unrelated_overwrites_preserved_this_pass=True",
                 len(removed), len(TARGETS)-len(removed))


async def setup(bot):
    await bot.add_cog(LegacyBingoCleanup(bot))
