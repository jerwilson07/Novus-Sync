"""Only the opt-in Events role may be notified by new event announcements."""
import logging
import discord

from novus_roles import GUILD_ID, EVENTS_CHANNEL_ID, EVENTS_ROLE_ID
log=logging.getLogger(__name__)

def event_announcement_mentions(guild,channel):
    silent={"content":None,"allowed_mentions":discord.AllowedMentions.none()}
    if guild.id!=GUILD_ID or channel.id!=EVENTS_CHANNEL_ID or channel.guild.id!=GUILD_ID:
        raise ValueError("Event announcement destination mismatch")
    role=guild.get_role(EVENTS_ROLE_ID)
    if role is None or not (role.mentionable or channel.permissions_for(guild.me).mention_everyone):
        log.warning("Events role cannot be notified; publishing silently")
        return silent
    return {"content":role.mention,"allowed_mentions":discord.AllowedMentions(
        roles=[role],users=False,everyone=False,replied_user=False)}
