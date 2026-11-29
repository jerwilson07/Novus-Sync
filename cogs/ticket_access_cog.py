"""Manage participants in existing MEE6 tickets without replacing MEE6."""
import logging

import discord
from discord import app_commands
from discord.ext import commands

from novus_roles import ROLE_IDS
from novus_logging import check

logger = logging.getLogger("WOMBot")
GUILD_ID = 1532817291048124466
STAFF_IDS = frozenset(ROLE_IDS[name] for name in (
    "founder", "council", "moderator", "trial moderator",
))
TICKET_CATEGORY_IDS = frozenset((
    1560643746188632205,  # Application-tickets
    1560642906518331402,  # Learn-A-Raid tickets
    1560644228420341770,  # Raid-Elder-tickets
    1560643971623944203,  # PVM-Diary-tickets
    1532957347507601419,  # Misc-tickets (MEE6 reports)
))
PARTICIPANT_ALLOW = (
    "view_channel", "read_message_history", "send_messages", "attach_files",
    "embed_links", "add_reactions", "use_external_emojis",
)
PARTICIPANT_DENY = (
    "manage_messages", "manage_channels", "manage_roles",
    "mention_everyone", "manage_threads", "manage_webhooks",
    "create_private_threads", "create_public_threads",
)


def is_staff(member):
    return any(role.id in STAFF_IDS for role in member.roles)


def participant_overwrite(existing, add):
    # Modify only the selected member's overwrite; leave MEE6 and staff intact.
    if add:
        for permission in PARTICIPANT_ALLOW:
            setattr(existing, permission, True)
        for permission in PARTICIPANT_DENY:
            setattr(existing, permission, False)
    else:
        for permission in PARTICIPANT_ALLOW + PARTICIPANT_DENY:
            setattr(existing, permission, None)
        # Explicitly deny view, even if another role allows it.
        existing.view_channel = False
    return existing


class TicketAccessCog(commands.Cog):
    ticket = app_commands.Group(
        name="ticket", description="Manage participants in an existing Novus ticket",
        guild_only=True,
    )

    def __init__(self, bot):
        self.bot = bot

    async def change_access(self, interaction, member, add):
        guild = interaction.guild
        channel = interaction.channel
        actor = interaction.user
        if (guild is None or guild.id != GUILD_ID
                or not isinstance(actor, discord.Member) or not is_staff(actor)):
            await interaction.response.send_message("Novus staff only.", ephemeral=True)
            return
        if (not isinstance(channel, discord.TextChannel)
                or channel.category_id not in TICKET_CATEGORY_IDS):
            await interaction.response.send_message(
                "Run this command inside an existing MEE6 ticket.", ephemeral=True)
            return
        if member.bot or is_staff(member) or member.guild_permissions.administrator or member.id == guild.owner_id:
            await interaction.response.send_message(
                "This command is for non-staff human participants only.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            # Refresh the channel and target before editing to avoid stale overwrites.
            channel = await guild.fetch_channel(channel.id)
            member = await guild.fetch_member(member.id)
            if (not isinstance(channel, discord.TextChannel)
                    or channel.category_id not in TICKET_CATEGORY_IDS
                    or not channel.permissions_for(actor).view_channel
                    or member.bot or is_staff(member)
                    or member.guild_permissions.administrator or member.id == guild.owner_id):
                await interaction.followup.send("Ticket or participant is no longer eligible.", ephemeral=True)
                return
            if channel.permissions_for(guild.default_role).view_channel:
                await interaction.followup.send(
                    "This ticket is not private at the @everyone level. Fix its privacy before using this command.",
                    ephemeral=True)
                return
            await channel.set_permissions(
                member,
                overwrite=participant_overwrite(channel.overwrites_for(member), add),
                reason=f"Novus ticket {'add' if add else 'remove'} by staff {actor.id}",
            )
            refreshed = await guild.fetch_channel(channel.id)
            perms = refreshed.permissions_for(member)
        except discord.HTTPException:
            logger.exception("Ticket access edit or verification failed")
            await interaction.followup.send(
                "Could not complete or verify the permission change. Check the ticket's permissions before retrying.",
                ephemeral=True)
            return
        link = f"https://discord.com/channels/{guild.id}/{channel.id}"
        if add:
            missing = [p for p in PARTICIPANT_ALLOW if not getattr(perms, p)]
            unexpected = [p for p in PARTICIPANT_DENY if getattr(perms, p)]
            if missing or unexpected:
                await interaction.followup.send(
                    "Permission change applied, but verification found a problem. "
                    f"Missing: {', '.join(missing) or 'none'}. "
                    f"Unexpected: {', '.join(unexpected) or 'none'}.\n{link}",
                    ephemeral=True)
                return
            dm_sent = True
            try:
                await member.send(
                    f"Novus staff have invited you to a private ticket. Open it here: {link}\n"
                    "You can read the existing conversation and reply there.",
                    allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                dm_sent = False
            notice = f"{check()} {member.mention} was added to this ticket by {actor.mention}."
            result = f"{check()} Access verified for {member.mention}.\n{link}\n"
            result += "Direct link sent by DM." if dm_sent else "DM unavailable. Share the direct link with the participant."
        else:
            if perms.view_channel:
                await interaction.followup.send(
                    f"Removal could not be verified. {member.mention} still has access.\n{link}",
                    ephemeral=True)
                return
            notice = f"{check()} {member.mention} was removed from this ticket by {actor.mention}."
            result = f"{check()} Access revoked and verified for {member.mention}.\n{link}"
        try:
            await refreshed.send(
                notice,
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False, users=[member] if add else []),
            )
        except discord.HTTPException:
            result += "\nTicket notification failed; permission verification succeeded."
        await interaction.followup.send(result, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @ticket.command(name="add", description="Give a person verified access to this ticket and send them its link")
    @app_commands.describe(member="Person to invite (they can read previous messages)")
    async def add(self, interaction: discord.Interaction, member: discord.Member):
        await self.change_access(interaction, member, True)

    @ticket.command(name="remove", description="Revoke a person's access to this ticket")
    @app_commands.describe(member="Person whose ticket access should be revoked")
    async def remove(self, interaction: discord.Interaction, member: discord.Member):
        await self.change_access(interaction, member, False)


async def setup(bot):
    await bot.add_cog(TicketAccessCog(bot))
