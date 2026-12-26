"""Idempotent, read-only Novus Points channel, with the dropdown as its index."""
import asyncio
import logging
import discord
import ranking_guide as guide
from ranking_guide_sprites import provision_achievement_sprites,bind_application_sprites,npc_icon
from novus_channels import GUILD_ID

LOG=logging.getLogger(__name__)
GUIDE_CHANNEL_ID=1586419536272429127
NO_MENTIONS=discord.AllowedMentions.none()

def read_only_overwrites(join,bot_member):
    """Preserve the channel’s current visibility, but stop regular writing."""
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

def channel_owned(channel):
    return (isinstance(channel,discord.TextChannel) and channel.guild.id==GUILD_ID
            and channel.id==GUIDE_CHANNEL_ID and channel.topic in (guide.GUIDE_TOPIC,guide.LEGACY_GUIDE_TOPIC))

def branded_name(name):
    """Only rename the old guide suffix, preserving its category and icon prefix."""
    if name.endswith("novus-points-system"):return name
    for suffix in ("clan-points","novus-points"):
        if name.endswith(suffix):return name[:-len(suffix)]+"novus-points-system"
    raise ValueError("Unexpected points channel name; preserved")

async def publish(bot,guild):
    if not guild or guild.id!=GUILD_ID or not guild.me:raise ValueError("Expected Novus guild")
    # The owner can move the existing channel freely. Its verified Discord ID
    # is permanent routing; rename only the approved suffix and topic, never move or recreate.
    channel=await guild.fetch_channel(GUIDE_CHANNEL_ID)
    if not channel_owned(channel):raise ValueError("Unrecognized Novus Points channel")
    expected=read_only_overwrites(channel,guild.me)
    target_name=branded_name(channel.name)
    edits={}
    if channel.name!=target_name:edits["name"]=target_name
    if channel.topic!=guide.GUIDE_TOPIC:edits["topic"]=guide.GUIDE_TOPIC
    if channel.overwrites!=expected:edits["overwrites"]=expected
    if edits:await channel.edit(**edits,reason="Maintain Novus Points reference and approved branding")
    checked=await guild.fetch_channel(GUIDE_CHANNEL_ID)
    if not channel_owned(checked) or checked.name!=target_name or checked.topic!=guide.GUIDE_TOPIC or checked.overwrites!=expected or not checked.permissions_for(guild.me).send_messages:
        raise ValueError("Novus Points channel permission readback mismatch")
    # Start with the existing authentic emojis, then resolve the missing Wiki sprites.
    try:
        bind_application_sprites(await bot.fetch_application_emojis())
        results,missing=await asyncio.wait_for(provision_achievement_sprites(bot),timeout=160)
        LOG.info("Novus Points OSRS sprites available=%s missing=%s",len(results)-len(missing),len(missing))
        LOG.info("Novus Points unresolved sprite keys=%s",[(key,results.get(key,"unknown")) for key in missing])
        LOG.info("Novus Points NPC models available=%s/%s",sum(bool(npc_icon(src)) for src in guide.SOURCES),len(guide.SOURCES))
    except Exception as exc:
        LOG.warning("Novus Points sprite provisioning incomplete: %s",type(exc).__name__)
        try:bind_application_sprites(await bot.fetch_application_emojis())
        except Exception:pass
    desired=await guide.build_guide(guild)
    from panel_editor import create_editor
    editor,bridge=create_editor(bot,checked,desired)
    existing=[m async for m in checked.history(limit=100,oldest_first=True)]
    if len(existing)>len(desired):raise ValueError("Unexpected Novus Points channel history")
    for i,m in enumerate(existing):
        if (m.author.id!=guild.me.id or m.webhook_id or m.content or m.attachments or m.components
            or len(m.embeds)!=1 or m.embeds[0].title!=desired[i].title):
            raise ValueError("Unexpected Novus Points channel content; preserved")
    # A durable journal protects manually saved descriptions across restarts;
    # recover interrupted edits before any card can be overwritten.
    if editor:
        for i in range(len(desired)):
            editor.recover(i,existing[i] if i<len(existing) else None)
    for i,embed in enumerate(desired):
        if editor:embed=editor.desired(i)
        if i<len(existing):
            msg=existing[i]
            if (msg.embeds[0].description!=embed.description or msg.embeds[0].thumbnail.url!=embed.thumbnail.url or msg.embeds[0].colour!=embed.colour):
                msg=await msg.edit(embed=embed,allowed_mentions=NO_MENTIONS)
        else:msg=await checked.send(embed=embed,allowed_mentions=NO_MENTIONS,silent=True)
        fresh=await checked.fetch_message(msg.id)
        if (len(fresh.embeds)!=1 or fresh.embeds[0].title!=embed.title or fresh.embeds[0].description!=embed.description
            or fresh.embeds[0].thumbnail.url!=embed.thumbnail.url or fresh.embeds[0].colour!=embed.colour):
            raise ValueError("Novus Points card readback mismatch")
        if editor:editor.snapshot_row(i,fresh)
    guide.PUBLISHED_GUIDE_ID=checked.id
    LOG.info("Novus Points channel verified channel=%s name=%s cards=%s position=%s",checked.id,checked.name,len(desired),checked.position)

    if editor and bridge:
        LOG.info("Panel editor inventory verified cards=%s",len(editor.snapshot()))
        task=getattr(bot,"_panel_editor_task",None)
        if task is None or task.done():
            bot._panel_editor_task=asyncio.create_task(editor.exchange(*bridge),name="council-panel-editor")
