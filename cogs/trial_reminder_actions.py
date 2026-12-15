"""Private trial reminder actions. Staff retain all approval authority."""
import datetime as dt
import logging
import re

import discord
from novus_brand_palette import CHAMPAGNE
from trial_ticket_topic import trial_ticket_identity, trial_ticket_topic

from novus_roles import GUILD_ID, STAFF_IDS, APPLICATION_CATEGORY_ID
from trial_policy import TRIAL_HUB_URL, REQUIRED_VOUCHES, RAIDS, EXTRAS, STANDARD_RAID_KC, ALTERNATE_RAID_KC, kc_qualification
from rpp_progress import rpp_progress, rpp_complete

logger = logging.getLogger("WOMBot")
SUPPORT_CATEGORY_ID = 1532957347507601419
ACTION_FOOTER = re.compile(r"Novus Sync - Trial Management • (final week|soon|expired) (\d+) (\d+)")
APPLY_ID = "novus:trial:dm-apply:v1"
SUPPORT_ID = "novus:trial:dm-support:v1"

def action_marker(embed):
    return ACTION_FOOTER.fullmatch(embed.footer.text or "") if embed else None

def current_ca(payload, now):
    evidence = payload.get("runeprofile") or {}
    try:
        ca_age = now.date() - dt.date.fromisoformat(evidence.get("updated") or "")
        if not dt.timedelta(0) <= ca_age <= dt.timedelta(days=7):
            return {}
    except (ValueError, TypeError):
        return {}
    return evidence if evidence.get("status") == "verified" else {}

def progress_summary(pathway, payload, now, count=None):
    """Current progress, with explicit unknowns instead of invented zero values."""
    from cogs.trial_progress_cog import fresh
    if pathway == "raidtrial":
        if count is None:
            return "Vouch count could not be verified."
        return f"**{count}/{REQUIRED_VOUCHES} unique member vouches**\n{max(0, REQUIRED_VOUCHES-count)} remaining"
    if not payload or not fresh(payload, now):
        return None
    values = payload.get("values") or {}
    if pathway == "kc":
        total, qualified = kc_qualification(values)
        known = [type(values.get(k)) is int and values[k] >= 0 for _,k in RAIDS]
        if not any(known):
            return "Raid KC could not be verified."
        cape = any(type(values.get(k)) is int and values[k]>0 for _,k in EXTRAS)
        target = ALTERNATE_RAID_KC if cape else STANDARD_RAID_KC
        lines = [f"**{'At least ' if not all(known) else ''}{total:,}/{target} raid KC**"]
        if qualified:
            lines.append("Direct-entry KC requirement met.")
        else:
            lines.append(f"{'Up to ' if not all(known) else ''}{max(0,target-total):,} raid KC remaining to this target")
        if cape:
            lines.append("Inferno / Colosseum requirement met.")
        return "\n".join(lines)
    if pathway == "rpp":
        progress = rpp_progress(values,current_ca(payload,now).get("tasks"))
        known = [t for t in progress["ca"] if t["status"] in ("complete","incomplete")]
        if known:
            lines = [f"**{progress['ca_completed']}/{progress['ca_total']} required CAs confirmed**"]
            if len(known) != progress["ca_total"]:
                lines.append("Some CA data is unverified.")
        else:
            lines = ["Required Combat Achievements: unverified"]
        remaining = []
        for boss in progress["kc"]:
            if boss["kc"] is None:
                remaining.append(f"• {boss['name']}: unverified")
            elif boss["kc"] < boss["minimum"]:
                remaining.append(f"• {boss['name']}: {boss['kc']}/{boss['minimum']} KC")
        lines += ["**Remaining KC requirements**", *remaining] if remaining else ["All KC benchmarks met."]
        return "\n".join(lines)
    return None

def recommendation(pathway, payload, now, *, ready=False, count=None):
    """Share only verified evidence; current ready status takes precedence."""
    from cogs.trial_progress_cog import fresh
    from cogs.application_cog import applicant_ca_context
    if pathway == "raidtrial" and count is not None and count >= REQUIRED_VOUCHES:
        return "Your vouch requirement is met. Apply for full membership for staff review."
    if not payload or not fresh(payload, now):
        if ready:
            return "Your current progress is ready for staff review. Apply for full membership."
        return "Update Wise Old Man and RuneProfile so staff can assess your best pathway. Request an extension if you need more time."
    values = payload.get("values") or {}
    _, qualified = kc_qualification(values)
    if qualified:
        return f"Direct-entry KC requirements met ({qualified}). Apply for full membership for staff review."
    evidence = current_ca(payload, now)
    rpp = rpp_progress(values, evidence.get("tasks"))
    if rpp_complete(rpp):
        return ("Your RPP KC and CA benchmarks are met. Apply for full membership for staff review."
                if pathway == "rpp" else "Consider RPP: your KC and CA benchmarks are met. Request a pathway review.")
    if ready:
        return "Your current progress is ready for staff review. Apply for full membership."
    _, advice = applicant_ca_context(values, evidence)
    first = advice.splitlines()[0]
    if "KC pathway" in first:
        if pathway == "kc":
            return "Continue KC Progression. You are approaching the full membership requirements."
        if all(type(values.get(k)) is int and values[k] >= 0 for _, k in RAIDS) and (any(type(values.get(k)) is int and values[k] > 0 for _, k in EXTRAS) or all(type(values.get(k)) is int and values[k] >= 0 for _, k in EXTRAS)):
            return "Consider KC Progression: you are close to the direct-entry KC requirements. Request a pathway review."
        return "You may be close to the KC requirements. Update WOM to verify the remaining KC before changing pathways."
    if "Raid Trial" in first:
        if pathway == "raidtrial":
            return "Continue your Raid Trial and collect the remaining unique member vouches."
        if "RPP or Raid Trial" in first and pathway == "rpp":
            return "Continue RPP based on your existing progress, or discuss Raid Trial with staff."
        return "Consider Raid Trial based on your demonstrated PvM experience. This pathway requires three unique member vouches."
    if "RPP" in first or "Raid Prep Program" in first:
        if pathway == "rpp":
            return "Continue the Raid Prep Program. Focus on your remaining KC and Combat Achievements."
        return "Consider the Raid Prep Program based on your current KC and Combat Achievement progress."
    return "Continue your current pathway, or ask staff to review your options if you need more time."

def private_ticket(channel, member):
    guild = member.guild
    if channel.guild.id != guild.id or channel.permissions_for(guild.default_role).view_channel:
        return False
    p = channel.permissions_for(member)
    if not (p.view_channel and p.send_messages):
        return False
    for role in guild.roles:
        if role.id not in STAFF_IDS and not role.is_bot_managed() and not role.permissions.administrator and channel.permissions_for(role).view_channel:
            return False
    for target, overwrite in channel.overwrites.items():
        if overwrite.view_channel is True and not isinstance(target, discord.Role) and target.id not in (member.id, guild.me.id):
            if not isinstance(target, discord.Member) or not any(r.id in STAFF_IDS for r in target.roles):
                return False
    return True

class TrialActionView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog
        self.add_item(discord.ui.Button(label="Trial Member Hub", url=TRIAL_HUB_URL, row=0))

    @discord.ui.button(label="Apply for Full Membership", style=discord.ButtonStyle.success, custom_id=APPLY_ID, row=1)
    async def apply(self, interaction, button):
        await self.cog.open_reminder_ticket(interaction, "application")

    @discord.ui.button(label="Request Extension / Pathway Change", style=discord.ButtonStyle.primary, custom_id=SUPPORT_ID, row=2)
    async def support(self, interaction, button):
        await self.cog.open_reminder_ticket(interaction, "support")

async def open_ticket(cog, interaction, kind):
    from cogs import application_cog as app
    from cogs.trial_kc_eligibility_cog import episode
    from cogs.vouches_cog import is_trial
    from cogs.ticket_introduction import metadata
    from cogs.ticket_access_cog import ticket_open_state
    if interaction.guild_id is not None or not interaction.message or interaction.message.author.id != cog.bot.user.id or not interaction.message.embeds:
        return await interaction.response.send_message("Use this button in your Novus trial reminder DM.", ephemeral=True)
    match = action_marker(interaction.message.embeds[0])
    if not match or kind not in ("application", "support"):
        return await interaction.response.send_message("This reminder is no longer valid.", ephemeral=True)
    await interaction.response.defer(thinking=True)
    async with cog.reminder_ticket_lock:
        try:
            guild = cog.bot.get_guild(GUILD_ID)
            tc = cog.bot.get_cog("TrialKCEligibilityCog")
            if not guild or not tc:
                raise RuntimeError("Trial service unavailable")
            member = await guild.fetch_member(interaction.user.id)
            current = episode(member.id)
            _, _, deadline = await tc.trial_timing(guild, member)
            if not is_trial(member) or not current or not deadline or current["episode_id"] != int(match[2]) or int(deadline.timestamp()) != int(match[3]):
                return await interaction.followup.send("This reminder is for an older or closed trial. Use your current reminder or contact staff.")
            category_id = APPLICATION_CATEGORY_ID if kind == "application" else SUPPORT_CATEGORY_ID
            category = await guild.fetch_channel(category_id)
            if not isinstance(category, discord.CategoryChannel):
                raise RuntimeError("Ticket category unavailable")
            identity = (kind, member.id, current["episode_id"])
            marker = trial_ticket_topic(*identity)
            candidates = []
            for ch in await guild.fetch_channels():
                if not isinstance(ch, discord.TextChannel) or ch.category_id != category_id:
                    continue
                row = app.get_report(ch.id) if kind == "application" else None
                if row and row[0] == member.id and app.final_approval(ch.id, row[2]):
                    continue
                info = metadata(ch.topic)
                native_owner = trial_ticket_identity(ch.topic)
                if native_owner and native_owner[0]==kind and native_owner[1]==member.id:
                    # Do not reuse approved applications or support tickets from an older episode.
                    if kind == "application" and row and app.final_approval(ch.id, row[2]):
                        continue
                    if native_owner == identity or (kind == "application" and row and row[0] == member.id):
                        candidates.append(ch)
                    continue
                if row and row[0] == member.id and not app.final_approval(ch.id, row[2]):
                    if app.native_review_ticket(ch):
                        candidates.append(ch)
                    else:
                        opening = await app.application_ticket_opening(ch)
                        if opening and ticket_open_state(opening):
                            candidates.append(ch)
                    continue
                if info and info[2] == member.id and ((kind == "application" and info[1] == "application") or (kind == "support" and info[1] == "support")):
                    opening = await app.application_ticket_opening(ch)
                    if opening and ticket_open_state(opening):
                        candidates.append(ch)
            if len(candidates) > 1:
                raise RuntimeError("Multiple active tickets; staff review required")
            if candidates:
                channel = await guild.fetch_channel(candidates[0].id)
                if not private_ticket(channel, member):
                    raise RuntimeError("Existing ticket permissions unsafe")
            else:
                overwrites = {guild.default_role: discord.PermissionOverwrite(view_channel=False),
                              member: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, attach_files=True),
                              guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, manage_channels=True, attach_files=True, embed_links=True)}
                roles = [guild.get_role(rid) for rid in STAFF_IDS]
                roles = [role for role in roles if role is not None]
                if len(roles) != len(STAFF_IDS):
                    raise RuntimeError("Staff roles unavailable")
                for role in roles:
                    overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, attach_files=True, embed_links=True)
                name = re.sub(r"[^a-z0-9-]", "-", member.display_name.casefold()).strip("-") or str(member.id)
                channel = await guild.create_text_channel(f"{name[:70]}-{kind}", category=category, topic=marker, overwrites=overwrites, reason="Trial member requested review from DM")
                channel = await guild.fetch_channel(channel.id)
                if not private_ticket(channel, member):
                    raise RuntimeError("New ticket privacy verification failed")
            # Update a matching private current-episode legacy topic on reuse.
            if trial_ticket_identity(channel.topic)==identity and channel.topic!=marker:
                await channel.edit(topic=marker,reason="Readable trial ticket topic")
                channel=await guild.fetch_channel(channel.id)
                if channel.topic!=marker or not private_ticket(channel,member):
                    raise RuntimeError("Trial ticket topic readback failed")
            # Recover context if a prior click created a channel but did not finish.
            context_marker = f"Novus Sync - Trial Ticket | {current['episode_id']} | {kind}"
            existing = False
            async for msg in channel.history(limit=100):
                if msg.author.id == cog.bot.user.id and msg.embeds and msg.embeds[0].footer.text == context_marker:
                    existing = True
                    break
            if not existing:
                card = interaction.message.embeds[0].copy()
                card.title = "Novus Trial | " + ("Membership Application" if kind == "application" else "Support Request")
                card.description = ("Requested full membership review." if kind == "application" else "Requested an extension or pathway review. Please explain what you would like changed.")
                card.colour=discord.Colour(CHAMPAGNE)
                card.set_footer(text=context_marker)
                roles = [guild.get_role(rid) for rid in STAFF_IDS]
                roles = [role for role in roles if role is not None]
                await channel.send(f"{member.mention} " + " ".join(r.mention for r in roles), embed=card,
                    allowed_mentions=discord.AllowedMentions(everyone=False, users=[member], roles=roles))
            if kind == "application":
                application = cog.bot.get_cog("ApplicationCog")
                if not application:
                    raise RuntimeError("Application service unavailable")
                await application.publish(channel)
                row = app.get_report(channel.id)
                if row and row[0] == member.id and app.native_review_ticket(channel):
                    await application.ensure_native_delete_button(channel, row[2])
            link = discord.ui.View(timeout=None)
            link.add_item(discord.ui.Button(label="Open Application" if kind == "application" else "Open Support Ticket", url=channel.jump_url))
            await interaction.followup.send("Your private ticket is ready.", view=link)
            logger.info("Trial DM ticket ready member=%s kind=%s channel=%s",member.id,kind,channel.id)
        except Exception:
            logger.exception("Trial DM ticket request failed member=%s kind=%s", interaction.user.id,kind)
            await interaction.followup.send("Could not safely open or verify your ticket. Please contact Novus staff for assistance.")
