"""Manage participants in existing MEE6 tickets without replacing MEE6."""
import logging
import asyncio
import datetime as dt
import re
import sqlite3
from contextlib import closing

import discord
from novus_artwork import novus_icon_url
from discord import app_commands
from discord.ext import commands, tasks

from novus_roles import ROLE_IDS, APPLICATION_CATEGORY_ID
from native_ticket_policy import native_ticket_marker, parse_topic
from novus_brand_palette import CHAMPAGNE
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
MEE6_ID = 159985870458322944
OTHER_TICKET_CATEGORIES = TICKET_CATEGORY_IDS - {APPLICATION_CATEGORY_ID}
TICKET_IDLE_PERIOD = dt.timedelta(hours=48)
TICKET_IDLE_TEXT = "Just checking in on your Novus ticket. If you still need assistance, please reply here when you have a chance. If everything is resolved, let staff know."


def ticket_control_label(item):
    """Accept plain labels and labels decorated with Unicode/custom emoji."""
    label=str(getattr(item,"label","") or "").strip().casefold()
    label=re.sub(r"<a?:[a-z0-9_]+:\d+>", "",label)
    return re.sub(r"^[^a-z]+|[^a-z]+$", "",label)


def ticket_controls(message):
    if message.author.id!=MEE6_ID or not message.author.bot:
        return {}
    return {ticket_control_label(item):item for row in message.components for item in row.children}


def ticket_open_state(message):
    """Require enabled Close and no enabled Reopen on the original ticket card."""
    controls=ticket_controls(message)
    return ("delete" in controls and "close" in controls
            and not getattr(controls["close"],"disabled",True)
            and ("reopen" not in controls or getattr(controls["reopen"],"disabled",False)))


def ticket_idle_guidance(category,label):
    if category==1560642906518331402:
        return "Share your availability, raid experience and what you'd like to practice. [Raid guides](https://discord.com/channels/1532817291048124466/1558346492144656465)."
    if category==1560644228420341770:
        return "Coordinate your teaching run or ask staff about your evaluation. Review the criteria and feedback above."
    if category==1560643971623944203:
        return "Review your selected diary rank and any missing evidence. `/diary` Progress • `/mypbs` Approved PBs • `/pbproof` Replacement proof."
    return {
        "become staff":"Share your preferred role, experience and reasons for joining the staff team.",
        "suggestions":"Add any details about your suggestion or its benefit to Novus.",
        "support":"Let us know whether the issue is resolved or if you still need help.",
        "donation":"Confirm your intended contribution with staff before donating.",
        "report":"Add any relevant evidence or clarification if available. Keep sensitive details in this ticket.",
    }.get(label,"Let staff know if you still need assistance.")

def idle_embed(guild,label,category):
    title={"become staff":"Staff Application","suggestions":"Suggestions","support":"Support",
           "donation":"Donation","report":"Report","competition rewards":"Competition Rewards","feedback":"Feedback"}.get(label,
           {1560642906518331402:"Learn-A-Raid",1560644228420341770:"Raid Elder",
            1560643971623944203:"PvM Diary"}.get(category,"Ticket"))
    e=discord.Embed(title=f"NOVUS | {title} Check-In",
        description=ticket_idle_guidance(category,label),color=CHAMPAGNE)
    e.add_field(name="Next Step",value="Reply here if you need assistance or let staff know if you're finished.",inline=False)
    e.set_thumbnail(url=novus_icon_url(guild))
    return e

def reminder_db():
    return sqlite3.connect("wom_multi.db", timeout=0.1)


def initialize_reminders():
    with closing(reminder_db()) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS ticket_verified_creators (channel_id INTEGER PRIMARY KEY, creator_id INTEGER NOT NULL, opening_message_id INTEGER NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS ticket_idle_reminders (channel_id INTEGER PRIMARY KEY, creator_id INTEGER NOT NULL, message_id INTEGER NOT NULL)")


def opening_user_ids(message):
    """Extract explicit user mentions only, never role mentions or guessed usernames."""
    parts=[message.content or ""]
    for embed in message.embeds:
        parts.extend([embed.title or "",embed.description or ""])
        for field in embed.fields:
            parts.extend([field.name or "",field.value or ""])
    return {int(value) for value in re.findall(r"<@!?(\d+)>","\n".join(parts))}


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
        initialize_reminders()
        self._unresolved_creators = set()
        self.idle_ticket_loop.start()

    def cog_unload(self):
        self.idle_ticket_loop.cancel()

    @staticmethod
    def eligible_ticket(channel):
        return (isinstance(channel,discord.TextChannel) and channel.guild.id==GUILD_ID
                and channel.category_id in OTHER_TICKET_CATEGORIES
                and not channel.permissions_for(channel.guild.default_role).view_channel)

    async def resolve_ticket_creator(self,channel):
        """Prefer a recorded opener or explicit mention in the original MEE6 message."""
        with closing(reminder_db()) as conn:
            row=conn.execute("SELECT creator_id,opening_message_id FROM ticket_verified_creators WHERE channel_id=?",(channel.id,)).fetchone()
        if row:
            return row[0],row[1]
        # Only consider messages from the actual ticket bot near channel creation.
        # A staff invitation or a later human reply is not evidence of ownership.
        async for message in channel.history(limit=20,oldest_first=True):
            if message.created_at-channel.created_at>dt.timedelta(minutes=10):
                break
            if not ticket_open_state(message):
                continue
            ids=opening_user_ids(message)
            if len(ids)!=1:
                # No unambiguous opening mention: do not guess an owner.
                continue
            did=next(iter(ids))
            try:
                member=channel.guild.get_member(did) or await channel.guild.fetch_member(did)
            except discord.NotFound:
                return None,None
            if member.bot or not channel.permissions_for(member).view_channel:
                return None,None
            with closing(reminder_db()) as conn,conn:
                conn.execute("INSERT OR IGNORE INTO ticket_verified_creators VALUES (?,?,?)",(channel.id,did,message.id))
            logger.info("Ticket creator verified channel=%s creator=%s opening=%s",channel.id,did,message.id)
            return did,message.id
        return None,None

    async def native_idle_owner(self,channel):
        identity=parse_topic(channel.topic,channel.guild.id,channel.category_id)
        adapter=self.bot.get_cog("NativeTicketCog")
        if not identity or not adapter or not adapter.production:
            return None
        kind,owner_id=identity
        record=await asyncio.to_thread(adapter.store.by_channel,channel.id)
        if (not record or record.kind!=kind or record.owner_id!=owner_id
                or record.state!="open"
                or not await asyncio.to_thread(adapter.store.is_public_ticket,record.number)):
            return None
        owner=await adapter.verified_owner(channel,kind)
        return owner if owner and owner.id==owner_id else None

    async def remind_idle_ticket(self,channel):
        if not self.eligible_ticket(channel):
            return
        cutoff=dt.datetime.now(dt.timezone.utc)-TICKET_IDLE_PERIOD
        if channel.created_at>cutoff:
            return
        with closing(reminder_db()) as conn:
            if conn.execute("SELECT 1 FROM ticket_idle_reminders WHERE channel_id=?",(channel.id,)).fetchone():
                return
        if not channel.guild.me:
            return
        perms=channel.permissions_for(channel.guild.me)
        if not (perms.view_channel and perms.read_message_history and perms.send_messages):
            return
        native=native_ticket_marker(channel.topic)
        if native:
            owner=await self.native_idle_owner(channel)
            did,opening_id=(owner.id,channel.id) if owner else (None,None)
        else:
            did,opening_id=await self.resolve_ticket_creator(channel)
        if not did:
            if channel.id not in self._unresolved_creators:
                self._unresolved_creators.add(channel.id)
                logger.warning("Idle ticket reminder withheld: creator not verified channel=%s native=%s",channel.id,native)
            return
        try:
            member=channel.guild.get_member(did) or await channel.guild.fetch_member(did)
        except discord.NotFound:
            return
        if member.bot:
            return
        creator_perms=channel.permissions_for(member)
        if not (creator_perms.view_channel and creator_perms.send_messages):
            return
        if not native:
            try:
                original=await channel.fetch_message(opening_id)
            except discord.NotFound:
                return
            if not ticket_open_state(original):
                return
        from cogs.ticket_introduction import metadata
        data=metadata(channel.topic) if not native else None
        if data and data[2]!=did:
            return
        label=({"staff":"become staff","winnings":"competition rewards"}.get(parse_topic(channel.topic,channel.guild.id,channel.category_id)[0],parse_topic(channel.topic,channel.guild.id,channel.category_id)[0]) if native else (data[1] if data else ""))
        card=idle_embed(channel.guild,label,channel.category_id)
        content=f"<@{did}>"
        legacy=f"<@{did}> {TICKET_IDLE_TEXT}"
        def delivered(message):
            return message.author.id==self.bot.user.id and (
                message.content==legacy or (message.content==content and
                any(e.footer.text=="Novus Sync - Ticket Check-In" or e.title==card.title for e in message.embeds)))
        # Recover an already-posted reminder if a restart interrupted its DB commit.
        previous=None
        async for message in channel.history(limit=None,after=discord.Object(id=opening_id)):
            if delivered(message):
                previous=message
                break
            if message.created_at>cutoff and not message.author.bot and not message.webhook_id:
                # A real conversation happened in the past 48 hours.
                return
            if message.created_at<=cutoff:
                break
        if previous is None:
            # Read older history too, to avoid duplicate pings even after another
            # 48 hours has passed following a lost database acknowledgement.
            async for message in channel.history(limit=None,after=discord.Object(id=opening_id)):
                if delivered(message):
                    previous=message
                    break
        if previous is None:
            # Refresh permissions/category before delivering a private reminder.
            live=await channel.guild.fetch_channel(channel.id)
            if not self.eligible_ticket(live) or not live.permissions_for(member).send_messages or not live.permissions_for(member).view_channel:
                return
            async for recent in live.history(limit=None,after=cutoff):
                if not recent.author.bot and not recent.webhook_id:
                    return
            if native:
                confirmed=await self.native_idle_owner(live)
                if not confirmed or confirmed.id!=did:
                    return
            else:
                try:
                    original=await live.fetch_message(opening_id)
                except discord.NotFound:
                    return
                if not ticket_open_state(original):
                    return
            previous=await live.send(content,embed=card,allowed_mentions=discord.AllowedMentions(users=[member],roles=False,everyone=False,replied_user=False))
        with closing(reminder_db()) as conn,conn:
            conn.execute("INSERT OR IGNORE INTO ticket_idle_reminders VALUES (?,?,?)",(channel.id,did,previous.id))
        logger.info("Ticket 48-hour inactivity reminder recorded channel=%s creator=%s message=%s",channel.id,did,previous.id)

    @tasks.loop(minutes=15)
    async def idle_ticket_loop(self):
        guild=self.bot.get_guild(GUILD_ID)
        if not guild:
            return
        for channel in guild.text_channels:
            if not self.eligible_ticket(channel):
                continue
            try:
                await self.remind_idle_ticket(channel)
            except discord.NotFound:
                continue
            except Exception:
                logger.exception("Idle ticket reminder check failed channel=%s",channel.id)

    @idle_ticket_loop.before_loop
    async def before_idle_ticket_loop(self):
        await self.bot.wait_until_ready()

    async def change_access(self, interaction, member, add):
        guild = interaction.guild
        channel = interaction.channel
        actor = interaction.user
        if native_ticket_marker(getattr(channel,"topic",None)):
            # Native participant mutations must use the durable report-only adapter.
            adapter=self.bot.get_cog("NativeTicketCog")
            if not adapter:
                await interaction.response.send_message("Native ticket access is unavailable.",ephemeral=True)
                return
            await adapter.change_participant(interaction,member.id,add)
            return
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
