"""Restore the staff Bingo planning channel; former deletion routine is retired."""
import asyncio
import logging
import discord
from discord.ext import commands
from novus_channels import GUILD_ID
from cogs.council_server_cleanup_cog import SYNC, done, finish

log = logging.getLogger("WOMBot")
VERSION = "restore-bingo-planning-20261214-v1"
NAME = "🎲│bingo-planning"
STAFF_CATEGORY = 1532825689299091697
POSITION = 25
# Explicit role overwrites from the 2026-12-14 09:32 UTC server export.
ROLE_PERMISSIONS = {
    GUILD_ID: {"view_channel": False},
    1532830960062693396: {"view_channel": True},
    1533587986204069908: {"view_channel": True},
    1555579727031435436: {"view_channel": True, "manage_messages": True,
                         "manage_threads": True, "mention_everyone": True,
                         "pin_messages": True},
}

def expected_overwrites():
    return {ident: discord.PermissionOverwrite(**perms) for ident, perms in ROLE_PERMISSIONS.items()}

def snapshot(overwrites):
    return {int(ident): tuple(p.value for p in ow.pair()) for ident, ow in overwrites.items()}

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
                await self.restore(guild)
            except Exception:
                log.exception("Bingo planning restoration failed; no completion receipt")

    async def restore(self, guild):
        raw = await guild._state.http.get_all_guild_channels(guild.id)
        category = await guild.fetch_channel(STAFF_CATEGORY)
        if not isinstance(category, discord.CategoryChannel) or category.guild.id != GUILD_ID:
            raise ValueError("Original staff category unavailable")
        expected = expected_overwrites()
        roles = {role.id: role for role in await guild.fetch_roles()}
        if not set(expected) <= set(roles):
            raise ValueError("Original channel roles unavailable")
        matches = [c for c in raw if c["name"].casefold() == NAME.casefold()]
        if len(matches) > 1:
            raise ValueError("Ambiguous existing planning channels")
        if matches:
            channel = await guild.fetch_channel(int(matches[0]["id"]))
        else:
            channel = await guild.create_text_channel(
                NAME, category=category, position=POSITION,
                overwrites={roles[ident]: ow for ident, ow in expected.items()},
                reason="Restore staff Bingo planning channel mistakenly included in retirement"
            )
        fresh = await guild.fetch_channel(channel.id)
        if not isinstance(fresh, discord.TextChannel) or fresh.category_id != STAFF_CATEGORY or fresh.name != NAME:
            raise ValueError("Restored channel identity mismatch")
        if snapshot({r.id: ow for r, ow in fresh.overwrites.items()}) != snapshot(expected):
            raise ValueError("Restored channel permission mismatch")
        if fresh.permissions_for(guild.default_role).view_channel:
            raise ValueError("Restored channel must not be public")
        await asyncio.to_thread(finish, VERSION)
        log.info("Bingo planning restored and verified channel_id=%s category_id=%s original_overwrites=True", fresh.id, STAFF_CATEGORY)

async def setup(bot):
    await bot.add_cog(LegacyBingoCleanup(bot))
