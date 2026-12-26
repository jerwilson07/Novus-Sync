"""Idempotent, read-only clan-points channel, with the dropdown as its index."""
import asyncio
import logging
import discord
import ranking_guide as guide
from ranking_guide_sprites import provision_achievement_sprites,bind_application_sprites
from novus_channels import GUILD_ID,JOIN_CHANNEL

LOG=logging.getLogger(__name__)
CHANNEL_NAME="📊｜clan-points"
NO_MENTIONS=discord.AllowedMentions.none()

def channel_key(name):
    return name.replace("｜","|").replace("│","|").replace("┃","|").split("|")[-1].strip()

def read_only_overwrites(join,bot_member):
    """Preserve join-novus visibility precisely, but stop regular writing."""
    guild=join.guild
    overwrites=dict(join.overwrites)
    overwrites.setdefault(guild.default_role,discord.PermissionOverwrite())
    for target,original in list(overwrites.items()):
        current=discord.PermissionOverwrite.from_pair(*original.pair())
        current.send_messages=False
        current.send_messages_in_threads=False
        current.create_public_threads=False
        current.create_private_threads=False
        current.add_reactions=False
        overwrites[target]=current
    bot=overwrites.get(bot_member,discord.PermissionOverwrite())
    bot.view_channel=True
    bot.read_message_history=True
    bot.send_messages=True
    bot.embed_links=True
    overwrites[bot_member]=bot
    return overwrites

def channel_owned(channel,join):
    return (isinstance(channel,discord.TextChannel) and channel.guild.id==GUILD_ID
            and channel.category_id==join.category_id and channel.topic==guide.GUIDE_TOPIC)

async def publish(bot,guild):
    if not guild or guild.id!=GUILD_ID or not guild.me:raise ValueError("Expected Novus guild")
    join=guild.get_channel(JOIN_CHANNEL)
    if not isinstance(join,discord.TextChannel) or not join.category:raise ValueError("Join channel unavailable")
    # Refuse to overwrite a hand-created channel or an ambiguous match.
    matches=[c for c in guild.text_channels if c.topic==guide.GUIDE_TOPIC]
    if not matches and any(channel_key(c.name)=="clan-points" for c in guild.text_channels):raise ValueError("Existing unowned clan points channel")
    if len(matches)>1 or matches and not channel_owned(matches[0],join):raise ValueError("Unrecognized clan points channel")
    expected=read_only_overwrites(join,guild.me)
    if matches:
        channel=matches[0]
        if channel.overwrites!=expected:
            await channel.edit(overwrites=expected,reason="Maintain read-only clan points reference")
    else:
        channel=await guild.create_text_channel(CHANNEL_NAME,category=join.category,topic=guide.GUIDE_TOPIC,
            overwrites=expected,reason="Requested permanent clan points guide")
        await channel.edit(position=join.position+1,reason="Place clan points guide beneath join-novus")
    checked=await guild.fetch_channel(channel.id)
    if not channel_owned(checked,join) or checked.overwrites!=expected or not checked.permissions_for(guild.me).send_messages:
        raise ValueError("Clan points channel permission readback mismatch")
    # Start with the existing authentic emojis, then resolve the missing Wiki sprites.
    try:
        bind_application_sprites(await bot.fetch_application_emojis())
        results,missing=await asyncio.wait_for(provision_achievement_sprites(bot),timeout=160)
        LOG.info("Clan points OSRS sprites available=%s missing=%s",len(results)-len(missing),len(missing))
    except Exception as exc:
        LOG.warning("Clan points sprite provisioning incomplete: %s",type(exc).__name__)
        try:bind_application_sprites(await bot.fetch_application_emojis())
        except Exception:pass
    desired=await guide.build_guide(guild)
    existing=[m async for m in checked.history(limit=100,oldest_first=True)]
    if len(existing)>len(desired):raise ValueError("Unexpected clan points channel history")
    for i,m in enumerate(existing):
        if (m.author.id!=guild.me.id or m.webhook_id or m.content or m.attachments or m.components
            or len(m.embeds)!=1 or m.embeds[0].title!=desired[i].title):
            raise ValueError("Unexpected clan points channel content; preserved")
    for i,embed in enumerate(desired):
        if i<len(existing):
            msg=existing[i]
            if (msg.embeds[0].description!=embed.description or msg.embeds[0].thumbnail.url!=embed.thumbnail.url or msg.embeds[0].colour!=embed.colour):
                msg=await msg.edit(embed=embed,allowed_mentions=NO_MENTIONS)
        else:msg=await checked.send(embed=embed,allowed_mentions=NO_MENTIONS,silent=True)
        fresh=await checked.fetch_message(msg.id)
        if len(fresh.embeds)!=1 or fresh.embeds[0].title!=embed.title or fresh.embeds[0].description!=embed.description:
            raise ValueError("Clan points card readback mismatch")
    guide.PUBLISHED_GUIDE_ID=checked.id
    LOG.info("Clan points channel verified channel=%s cards=%s position=%s",checked.id,len(desired),checked.position)
