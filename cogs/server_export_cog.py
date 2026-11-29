"""On-demand private inventory of Novus configuration, not user data."""
import io
import json
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

from novus_roles import ROLE_IDS

GUILD_ID = 1532817291048124466
COUNCIL_IDS = frozenset((ROLE_IDS["founder"], ROLE_IDS["council"]))


def authorized(guild_id, role_ids):
    return guild_id == GUILD_ID and bool(COUNCIL_IDS.intersection(role_ids))


def snowflake(value):
    return str(value) if value is not None else None


def enabled_permissions(permissions):
    return sorted(name for name, enabled in permissions if enabled)


def role_record(role):
    tags = role.tags
    return {
        "id": str(role.id), "name": role.name, "position": role.position,
        "color": str(role.color), "managed": role.managed,
        "mentionable": role.mentionable, "hoist": role.hoist,
        "permissions": enabled_permissions(role.permissions),
        "permission_bits": str(role.permissions.value),
        "bot_id": snowflake(getattr(tags, "bot_id", None)),
    }


def channel_record(channel):
    # Individual member overrides can identify people. Never export them.
    overwrites = []
    for target, overwrite in channel.overwrites.items():
        if not isinstance(target, discord.Role):
            continue
        allow, deny = overwrite.pair()
        overwrites.append({
            "role_id": str(target.id),
            "allow": enabled_permissions(allow),
            "deny": enabled_permissions(deny),
        })
    return {
        "id": str(channel.id), "name": channel.name, "type": str(channel.type),
        "category_id": snowflake(getattr(channel, "category_id", None)),
        "position": channel.position,
        "role_overwrites": sorted(overwrites, key=lambda item: item["role_id"]),
    }


def build_export(guild, requester, bot_member):
    # Only configuration visible to both the requester and the bot.
    channels = [
        c for c in guild.channels
        if c.permissions_for(requester).view_channel
        and c.permissions_for(bot_member).view_channel
    ]
    bot_role_ids = {r.id for r in bot_member.roles}
    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "guild": {"id": str(guild.id), "name": guild.name},
        "scope": "Configuration only; no member list, messages, threads, topics, or member permission overrides.",
        "roles": [role_record(r) for r in reversed(guild.roles)],
        "channels": [channel_record(c) for c in channels],
        "emojis": [
            {"id": str(e.id), "name": e.name, "animated": e.animated,
             "available": e.available, "markup": f"<{'a' if e.animated else ''}:{e.name}:{e.id}>",
             "allowed_role_ids": [str(r.id) for r in e.roles]}
            for e in guild.emojis
        ],
        "stickers": [{"id": str(s.id), "name": s.name, "format": str(s.format)}
                     for s in guild.stickers],
        "sync_bot": {
            "id": str(bot_member.id), "role_ids": sorted(str(i) for i in bot_role_ids),
            "permissions": enabled_permissions(bot_member.guild_permissions),
            "top_role_id": str(bot_member.top_role.id),
        },
    }


class ServerExportCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="serverexport", description="Privately export Novus configuration IDs for Council maintenance.")
    @app_commands.guild_only()
    @app_commands.checks.cooldown(1, 60.0, key=lambda i: (i.guild_id, i.user.id))
    async def serverexport(self, interaction: discord.Interaction):
        guild = interaction.guild
        member = interaction.user
        if (guild is None or not isinstance(member, discord.Member)
                or not authorized(guild.id, (r.id for r in member.roles))):
            await interaction.response.send_message("Only Novus Founder or Council may export configuration.", ephemeral=True)
            return
        if guild.me is None:
            await interaction.response.send_message("Bot configuration is not available. Try again later.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        # No disk writes, external destinations, additional API requests or member enumeration.
        data = build_export(guild, member, guild.me)
        payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        with io.BytesIO(payload) as buffer:
            attachment = discord.File(buffer, filename="novus-server-config.json")
            try:
                await interaction.followup.send(
                    f"**Novus configuration export**\n"
                    f"{len(data['roles'])} roles • {len(data['channels'])} visible channels • "
                    f"{len(data['emojis'])} emojis • {len(data['stickers'])} stickers\n"
                    "Council only. Keep this file private; do not publish it or share it without appropriate authorization.",
                    file=attachment, ephemeral=True,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            finally:
                attachment.close()

    @serverexport.error
    async def serverexport_error(self, interaction: discord.Interaction, error):
        if isinstance(error, app_commands.CommandOnCooldown):
            message = "Please wait a minute between configuration exports."
        else:
            message = "Configuration export failed. Contact Council if the issue persists."
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)


async def setup(bot):
    await bot.add_cog(ServerExportCog(bot))
