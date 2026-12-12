"""Only the opt-in Events role may be notified by new event announcements."""
import logging
import discord

GUILD_ID=1532817291048124466
EVENTS_CHANNEL_ID=1541481139204784208
EVENTS_ROLE_ID=1541481222113329192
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
