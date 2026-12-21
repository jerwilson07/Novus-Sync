"""Novus verification; reconcile clan RSNs through the shared WOM auto-link engine."""
import asyncio
import datetime
import logging
import re
import sqlite3
import io
from urllib.parse import urlsplit

import discord
from novus_logging import check, notice, _dismiss_private, start_logged_task
from discord import app_commands
from discord.ext import commands

from common import (CLAN_FRIEND_ROLE_ID, sanitize_rsn, has_non_clan_role, has_novus_member_role,
                    find_primary_wom_membership, nickname_rsn_parts, wom_display_rsn)
from novus_roles import ROLE_IDS, TENURE_IDS, canonical_role_names
from novus_artwork import novus_icon_url
from novus_brand_palette import CHAMPAGNE
from trial_policy import pathway_guidance, TRIAL_HUB_URL
from rsn_spelling import remember as remember_rsn_spelling
from cogs.tasks_cog import (
    NOVUS_GUILD_ID, NOVUS_COMMAND_ROLE_IDS,
    NOVUS_MOD_CHAT_CHANNEL_ID, has_verifiable_wom_roster,
    build_wom_server_nickname, nickname_removal_needs_confirmation, nickname_change_confirmed,
)

logger = logging.getLogger("WOMBot")


def unique_role(guild, name):
    role = guild.get_role(ROLE_IDS[name.casefold()])
    if role is None:
        raise ValueError(f"Configured Novus role {name} is missing. Contact staff.")
    return role


def parse_rsn(value):
    parts = [p.strip() for p in re.split(r"[|/]", value)]
    if any(not re.fullmatch(r"[A-Za-z0-9 _-]{1,12}", p) or not p.strip(" _-")
           for p in parts):
        raise ValueError("Each RSN must be 1–12 valid OSRS characters.")
    keys = [" ".join(p.replace("_", " ").replace("-", " ").split()).casefold()
            for p in parts]
    if len(set(keys)) != len(keys):
        raise ValueError("Please enter each account only once.")
    nickname = re.sub(r"\s*([|/])\s*", r" \1 ", value.strip())
    if len(nickname) > 32:
        raise ValueError("The combined nickname must be 32 characters or fewer.")
    return nickname


def verified_display_nickname(cursor, guild_id, member_id, submission, current_nickname,
                              clan_member, roster):
    """Never display a newly submitted alt unless it is linked and present in WOM.

    Prior linked and displayed alts are kept during temporary roster outages
    or the existing 24-hour missing-alt guard; they are never re-added from
    a new submission without roster evidence.
    """
    submitted_parts = nickname_rsn_parts(submission)
    primary = submitted_parts[0]
    if not clan_member:
        return primary
    linked_alts = cursor.execute(
        "SELECT rsn, wom_id FROM alt_links WHERE guild_id=? AND discord_id=? ORDER BY rowid",
        (guild_id, member_id),
    ).fetchall()
    key = lambda name: sanitize_rsn(name).casefold()
    previous = {key(name): name for name in nickname_rsn_parts(current_nickname)[1:]}
    # A roster outage is not proof an existing displayed and linked alt departed.
    if roster is None:
        retained = [previous[key(name)] for name, _ in linked_alts if name and key(name) in previous]
        return build_wom_server_nickname(primary, retained, submission)
    memberships = roster["memberships"]
    saved_primary = cursor.execute(
        "SELECT rsn,wom_id FROM links WHERE guild_id=? AND discord_id=?",
        (guild_id, member_id),
    ).fetchone()
    primary_membership = find_primary_wom_membership(*saved_primary, memberships) if saved_primary else None
    if primary_membership is None:
        retained = [previous[key(name)] for name, _ in linked_alts if name and key(name) in previous]
        return build_wom_server_nickname(primary, retained, submission)
    verified, missing = [], []
    for name, player_id in linked_alts:
        entry = find_primary_wom_membership(name, player_id, memberships)
        if entry is None:
            missing.append(name)
        else:
            verified.append(wom_display_rsn(entry["player"], name))
    desired = build_wom_server_nickname(primary, verified, submission)
    guard = nickname_removal_needs_confirmation(current_nickname, desired, missing)
    if guard and not nickname_change_confirmed(cursor, guild_id, member_id, current_nickname, desired):
        retained = [previous[key(name)] for name in missing if name and key(name) in previous]
        return build_wom_server_nickname(primary, verified + retained, submission)
    if not guard:
        nickname_change_confirmed(cursor, guild_id, member_id, desired, desired)
    return desired


class VerifyModal(discord.ui.Modal, title="NOVUS | Account Verification"):
    username = discord.ui.TextInput(
        label="RSN - primary first",
        placeholder="Main | Clan Alt (if applicable)",
        min_length=1,
        max_length=32,
        required=True,
    )

    def __init__(self, cog):
        super().__init__(timeout=300)
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.verify_rsn(interaction, str(self.username.value))


class VerifyView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Verify Your RSN",
        emoji=check(),
        style=discord.ButtonStyle.success,
        custom_id="novus:verify:rsn:v1",
        row=0,
    )
    async def verify_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.guild_id != NOVUS_GUILD_ID:
            await notice(interaction, False, "This button is only available in Novus.", ephemeral=True)
            return
        await interaction.response.send_modal(VerifyModal(self.cog))



PANEL_TEXT = None
WELCOME_BANNER_URL = "https://raw.githubusercontent.com/jerwilson07/Novus-Apex/main/assets/Novus_Animated_Banner.webp"



def welcome_panel_embeds(image_url=None):
    banner = discord.Embed(color=CHAMPAGNE).set_image(url=WELCOME_BANNER_URL)
    verify = discord.Embed(
        title=f"{check()} RSN Verification",
        description=(
            "Enter your RuneScape username to verify your account and update your server nickname.\n\n"
            "List your primary account first, followed by any alts in Novus, separated by `|` or `/`.\n\n"
            "**Example:** `Minor Mohi | Echo Mohi`\n\n"
            "You can also use </rsn:1575000836361162773>."
        ),
        color=CHAMPAGNE,
    )
    invite = discord.Embed(
        title="Invite Your Friends",
        description="`https://discord.gg/novusosrs`",
        color=CHAMPAGNE,
    )
    if image_url:
        verify.set_image(url=image_url)
    return [banner, verify, invite]


def verified_chatbox_attachment(message):
    """Accept only a chatbox image attached to this specific panel."""
    if len(message.embeds) != 3:
        return None
    image = str(message.embeds[1].image.url or "")
    for attachment in message.attachments:
        if not re.fullmatch(r"novus-rsn-verification\.(png|gif|jpg|webp)", attachment.filename):
            continue
        parsed = urlsplit(image)
        # Discord returns signed CDN URLs; compare the attachment path, not its query string.
        actual = urlsplit(str(attachment.url))
        if (parsed.scheme == "https" and parsed.netloc in ("cdn.discordapp.com", "media.discordapp.net")
                and parsed.path == actual.path
                and parsed.path.endswith("/" + attachment.filename)):
            return image
    return None


async def original_chatbox_artwork(channel):
    """Recover the original, previously verified legacy illustration, never recreate it."""
    from cogs.native_ticket_cog import fetch_embedded_artwork
    source = await channel.fetch_message(1580796999110758411)
    if (source.author.id != 1574993086369505382 or len(source.embeds) != 1
            or not (source.embeds[0].title or "").endswith("NOVUS | RSN Verification")):
        raise ValueError("Original RSN artwork ownership mismatch")
    url = str(source.embeds[0].image.url or "")
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc not in
            ("cdn-longterm.mee6.xyz", "cdn.discordapp.com", "media.discordapp.net")
            or not parsed.path or parsed.username or parsed.password):
        raise ValueError("Original RSN artwork source mismatch")
    data = await fetch_embedded_artwork(url, 8 * 1024 * 1024)
    if data[:6] in (b"GIF87a", b"GIF89a"):
        ext = "gif"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = "png"
    elif data.startswith(b"\xff\xd8\xff"):
        ext = "jpg"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        ext = "webp"
    else:
        raise ValueError("Unsupported original RSN image format")
    return data, "novus-rsn-verification." + ext


def welcome_panel_matches(message, expected):
    def content(embed):
        return (embed.title, embed.description, embed.colour, embed.image.url,
                embed.thumbnail.url, embed.footer.text, bool(embed.fields))
    components = [c for row in message.components for c in row.children]
    return (
        not message.content and len(message.embeds) == len(expected)
        and [content(e) for e in message.embeds] == [content(e) for e in expected]
        and len(components) == 1
        and components[0].custom_id == "novus:verify:rsn:v1"
        and components[0].style == discord.ButtonStyle.success
        and components[0].label == "Verify Your RSN"
    )


class VerifyCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.locks = {}
        self.panel_lock = asyncio.Lock()
        self.panel_checked = False
        self.panel_message_id = None
        self.panel_channel_id = None
        self.restore_task = None
        self.restore_generation = 0

    def lock(self, member):
        return self.locks.setdefault(member.id, asyncio.Lock())

    async def log_approval(self, guild, actor, member, already, *, was_trial=False, pathway=None):
        channel = guild.get_channel(NOVUS_MOD_CHAT_CHANNEL_ID)
        if channel is None:
            logger.warning("Approval log channel unavailable")
            return False
        try:
            reviewed = already and not was_trial
            embed = discord.Embed(
                title="Membership Reviewed" if reviewed else f"{check()} Membership Approved",
                color=discord.Color(0x00A8E1) if reviewed else discord.Color.green(),
                timestamp=datetime.datetime.now(datetime.timezone.utc),
            )
            status = "Existing member • No promotion required" if reviewed else (f"{check()} Trial Member → Member" if was_trial else f"{check()} Member access granted")
            lines = [member.mention]
            if not reviewed:
                lines.append(f"**Pathway:** {pathway or 'Manual staff approval (/approve)'}")
            lines.append(f"**{'Reviewed by' if reviewed else 'Approved by'}:** {actor.mention}")
            # The approval title already confirms ordinary member access.
            # Preserve distinct review and trial-graduation outcomes.
            if reviewed or was_trial:
                lines.append(status)
            embed.description = lines[0] + "\n\n" + "\n".join(lines[1:])
            embed.remove_footer()
            embed.set_thumbnail(url=novus_icon_url(guild))
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            return True
        except discord.HTTPException:
            logger.exception("Could not log approval for %s", member.id)
            return False

    @app_commands.command(name="rsn", description="Set your server RSN and receive the Verified role.")
    @app_commands.describe(username="Clan accounts only, primary first (separate with | or /); guests enter their main RSN.")
    @app_commands.guild_only()
    async def rsn(self, interaction: discord.Interaction, username: str):
        await self.verify_rsn(interaction, username)

    async def verify_rsn(self, interaction: discord.Interaction, username: str):
        guild = interaction.guild
        if guild is None or guild.id != NOVUS_GUILD_ID:
            await notice(interaction, False, "This command is only available in Novus.", ephemeral=True)
            return
        try:
            nickname = parse_rsn(username)
            verified = unique_role(guild, "Verified")
        except ValueError as exc:
            await notice(interaction, False, str(exc), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        link_status = None
        roster = None
        try:
            async with self.lock(interaction.user):
                member = await guild.fetch_member(interaction.user.id)
                submitted = [sanitize_rsn(part).casefold() for part in re.split(r"[|/]", nickname)]
                with sqlite3.connect("wom_multi.db") as conn:
                    rows = conn.execute(
                        "SELECT rsn FROM links WHERE guild_id=? AND discord_id!=? "
                        "UNION ALL SELECT rsn FROM alt_links WHERE guild_id=? AND discord_id!=?",
                        (guild.id, member.id, guild.id, member.id),
                    ).fetchall()
                    own = conn.execute(
                        "SELECT rsn, wom_id FROM links WHERE guild_id=? AND discord_id=?",
                        (guild.id, member.id),
                    ).fetchone()
                claimed = {sanitize_rsn(row[0]).casefold() for row in rows if row[0]}
                if claimed.intersection(submitted):
                    await notice(interaction, True, "An entered RSN is already linked to another Discord account. Please contact staff.", ephemeral=True)
                    return
                clan_member = not has_non_clan_role(member) and (
                    has_novus_member_role(member) or
                    any(role.name.strip().casefold() == "trial member" for role in member.roles)
                )
                config_cog = self.bot.get_cog("ConfigCog")
                if clan_member and config_cog is not None:
                    try:
                        roster = await config_cog.fetch_autolink_roster(guild.id)
                        if not has_verifiable_wom_roster(roster):
                            roster = None
                    except Exception:
                        logger.warning("Could not retrieve WOM roster for RSN verification member=%s", member.id, exc_info=True)
                if own and own[0] and sanitize_rsn(own[0]).casefold() != submitted[0]:
                    # A different submitted primary is allowed only for a WOM-confirmed same-ID rename.
                    confirmed_rename = bool(own[1] is not None and roster and any(
                        (entry.get("player") or {}).get("id") == own[1]
                        and sanitize_rsn((entry.get("player") or {}).get("username") or "").casefold() == submitted[0]
                        for entry in roster.get("memberships", []) if isinstance(entry, dict)
                    ))
                    if not confirmed_rename:
                        await notice(interaction, True, "Your saved primary account differs from the submitted RSN. If you changed your in-game name, allow WOM to update your link first. To switch primary accounts, contact staff.", ephemeral=True)
                        return
                was_verified = verified in member.roles
                role_names = canonical_role_names(member)
                nickname_skipped = False
                if verified not in member.roles:
                    await member.add_roles(verified, reason="Novus /rsn")
                with sqlite3.connect("wom_multi.db") as conn:
                    remember_rsn_spelling(conn.cursor(), guild.id, member.id,
                                          re.split(r"[|/]", nickname))
                if clan_member:
                    link_status = "WOM link pending. Please retry /rsn or contact staff."
                    if roster is not None and config_cog is not None:
                        try:
                            result = await config_cog.run_autolink_for_guild(
                                guild, roster, submitted_member=member, submitted_nickname=nickname,
                            )
                            if not result.get("error"):
                                with sqlite3.connect("wom_multi.db") as conn:
                                    saved = conn.execute(
                                        "SELECT rsn, wom_id FROM links WHERE guild_id=? AND discord_id=?",
                                        (guild.id, member.id),
                                    ).fetchone()
                                if saved and saved[1] is not None and any(
                                    (entry.get("player") or {}).get("id") == saved[1]
                                    and sanitize_rsn((entry.get("player") or {}).get("username") or "").casefold() == submitted[0]
                                    for entry in roster.get("memberships", []) if isinstance(entry, dict)
                                ):
                                    link_status = "WOM primary account linked."
                        except Exception:
                            logger.exception("WOM auto-link failed after RSN verification member=%s", member.id)
                submitted_nickname = nickname
                with sqlite3.connect("wom_multi.db") as conn:
                    nickname = verified_display_nickname(
                        conn.cursor(), guild.id, member.id, submitted_nickname, member.nick,
                        clan_member, roster,
                    )
                displayed_keys = {sanitize_rsn(name).casefold() for name in nickname_rsn_parts(nickname)}
                omitted_alts = [name for name in nickname_rsn_parts(submitted_nickname)[1:]
                                if sanitize_rsn(name).casefold() not in displayed_keys]
                if member.nick != nickname:
                    try:
                        await member.edit(nick=nickname, reason="Novus /rsn")
                    except discord.Forbidden as exc:
                        bot_member = guild.me
                        protected = member.id == guild.owner_id or (
                            bot_member is not None and member.top_role >= bot_member.top_role
                        )
                        if exc.code != 50013 or not protected:
                            raise
                        nickname_skipped = True
                        logger.info("RSN nickname update skipped due to role hierarchy member=%s", member.id)
        except (discord.HTTPException, sqlite3.Error):
            logger.exception("RSN verification failed for %s", interaction.user.id)
            await notice(interaction, True, "Could not complete verification. Please contact staff or retry; some changes may already have applied.", ephemeral=True)
            return
        view = discord.ui.View()
        rsn = discord.utils.escape_markdown(nickname)
        if "member" in role_names:
            title = "RSN Updated"
            description = f"**RSN:** {rsn}\n\nYour existing clan roles and tenure are preserved."
            if not nickname_skipped:
                description += " Your nickname is synchronized."
        elif "trial member" in role_names:
            title = "RSN Updated"
            description = f"**RSN:** {rsn}\n\nTrial Member access unchanged."
            tc=self.bot.get_cog("TrialKCEligibilityCog")
            try:
                pathway,_,_=await tc.trial_timing(guild,member) if tc else (None,None,None)
            except Exception:
                logger.exception("Trial guidance unavailable after RSN verification member=%s",member.id)
                pathway=None
            description+="\n"+pathway_guidance(pathway,active=True)
            view.add_item(discord.ui.Button(
                label="Trial Member Hub",
                url=TRIAL_HUB_URL,
            ))
        else:
            title = "RSN Updated" if was_verified else "Verification Successful!"
            description = (
                f"**RSN:** {rsn}\n**Server access:** Verified\n\n"
                "Ready to join Novus? Review our requirements and submit an application."
            )
            view.add_item(discord.ui.Button(
                label="Join Novus",
                emoji="📋",
                url=f"https://discord.com/channels/{guild.id}/1537889319220551753",
            ))
        if nickname_skipped:
            description += "\n\nYour RSN spelling was saved. Discord role hierarchy prevents me from changing your nickname; please set your server nickname to the RSN above manually."
        if link_status is not None:
            description += "\n\n" + link_status
        if omitted_alts:
            description += "\n\nOnly linked alts in the Novus WOM roster may appear in your server nickname. Omitted: " + ", ".join(discord.utils.escape_markdown(name) for name in omitted_alts) + "."
        embed = discord.Embed(title=title, description=description, color=discord.Color.green())
        embed.remove_footer()
        logo = guild.icon or self.bot.user.display_avatar
        embed.set_thumbnail(url=logo.url)
        kwargs = {"view": view} if view.children else {}
        confirmation = await notice(interaction, True, embed=embed, ephemeral=True, wait=True, **kwargs)
        if confirmation is not None and confirmation.flags.ephemeral:
            start_logged_task(_dismiss_private(confirmation), name="novus-rsn-confirmation-dismiss")
        application_cog = self.bot.get_cog("ApplicationCog")
        if application_cog is not None:
            try:
                await application_cog.cache_verified(guild.id, member.id, nickname)
            except Exception:
                logger.exception("Could not cache verified applicant KC")

    async def compact_recent_approval(self):
        """Update only the requested approval card, without touching roles."""
        guild = self.bot.get_guild(NOVUS_GUILD_ID)
        channel = guild.get_channel(NOVUS_MOD_CHAT_CHANNEL_ID) if guild else None
        if not isinstance(channel, discord.TextChannel) or channel.id != NOVUS_MOD_CHAT_CHANNEL_ID or channel.guild.id != NOVUS_GUILD_ID or channel.permissions_for(guild.default_role).view_channel:
            return
        message = await channel.fetch_message(1577027921749475585)
        if message.author.id != self.bot.user.id or len(message.embeds) != 1:
            return
        old = message.embeds[0]
        if not (old.title or "").endswith("Membership Approved") or old.footer.text not in (None,"Novus Sync","Novus Sync - Membership Approval"):
            return
        target = "<@754985408470712321>"
        fields = {f.name: f.value.strip(" \n\u200b") for f in old.fields}
        if fields:
            if fields.get("Member", "").replace("<@!", "<@") != target:
                return
            if not all(fields.get(k) for k in ("Pathway", "Approved by")):
                return
            lines = [target, f"**Pathway:** {fields['Pathway']}",
                     f"**Approved by:** {fields['Approved by']}"]
        else:
            parts = [line.strip() for line in (old.description or "").splitlines() if line.strip()]
            if not parts or parts[0].replace("<@!", "<@") != target:
                return
            pathway = next((line for line in parts if line.startswith("**Pathway:** ")), None)
            approver = next((line for line in parts if line.startswith("**Approved by:** ")), None)
            if not pathway or not approver:
                return
            lines = [target, pathway, approver]
        embed = old.copy()
        embed.clear_fields()
        embed.description = lines[0] + "\n\n" + "\n".join(lines[1:])
        if not old.fields and old.description == embed.description:
            return
        await message.edit(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        for _ in range(4):
            confirmed = await channel.fetch_message(message.id)
            if confirmed.embeds and not confirmed.embeds[0].fields and confirmed.embeds[0].description == embed.description:
                logger.info("Spaced membership approval card verified message=%s", message.id)
                return
            await asyncio.sleep(2)
        logger.warning("Spaced membership approval card readback not confirmed message=%s", message.id)

    @commands.Cog.listener()
    async def on_ready(self):
        await self.ensure_panel(force=True)
        try:
            await self.compact_recent_approval()
        except Exception:
            logger.exception("Could not compact requested membership approval card")

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        if payload.guild_id == NOVUS_GUILD_ID and payload.message_id == self.panel_message_id:
            self.schedule_restore()

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload):
        if payload.guild_id == NOVUS_GUILD_ID and self.panel_message_id in payload.message_ids:
            self.schedule_restore()

    @staticmethod
    def is_welcome_post(message):
        if not (message.author.bot or message.webhook_id):
            return False
        for embed in message.embeds:
            title = (embed.title or "").casefold()
            if (any(text in title for text in ("welcome to novus", "verify your rsn", "spread the love"))
                    or any(text in title for text in ("novus | welcome", "novus | rsn verification", "novus | server invite"))):
                return True
        return False

    @commands.Cog.listener()
    async def on_message(self, message):
        if (
            message.guild is not None
            and message.guild.id == NOVUS_GUILD_ID
            and message.channel.id == self.panel_channel_id
            and message.author.id != self.bot.user.id
            and self.is_welcome_post(message)
        ):
            self.schedule_restore()

    def schedule_restore(self):
        self.restore_generation += 1
        if self.restore_task is None or self.restore_task.done():
            self.restore_task = asyncio.create_task(self.restore_panel())

    async def restore_panel(self):
        # Debounce the entire batch of republished welcome embeds.
        while True:
            generation = self.restore_generation
            await asyncio.sleep(20)
            if generation != self.restore_generation:
                continue
            await self.ensure_panel(force=True)
            if generation == self.restore_generation:
                return

    def cog_unload(self):
        if self.restore_task is not None:
            self.restore_task.cancel()

    async def migrate_welcome_panel(self, channel, message):
        """Update the bound panel in place; keep the button, invite, and banner."""
        fresh = await channel.fetch_message(message.id)
        if fresh.author.id != self.bot.user.id or fresh.webhook_id:
            raise ValueError("Verification panel ownership mismatch")
        image_url = verified_chatbox_attachment(fresh)
        expected = welcome_panel_embeds(image_url)
        if image_url and welcome_panel_matches(fresh, expected):
            logger.info("Native welcome panel and chatbox verified panel=%s", fresh.id)
            return
        try:
            if image_url:
                existing = next(a for a in fresh.attachments
                                if urlsplit(str(a.url)).path == urlsplit(image_url).path)
                data, filename = await existing.read(), existing.filename
            else:
                data, filename = await original_chatbox_artwork(channel)
        except Exception:
            # Never replace the original illustration with a fabricated substitute.
            logger.warning("Original RSN verification artwork unavailable; retaining functional panel", exc_info=True)
            if not image_url and not welcome_panel_matches(fresh, expected):
                await fresh.edit(content=None, embeds=expected, view=VerifyView(self),
                                 allowed_mentions=discord.AllowedMentions.none())
                readback = await channel.fetch_message(message.id)
                if not welcome_panel_matches(readback, expected):
                    raise ValueError("Verification panel fallback readback mismatch")
            return
        expected = welcome_panel_embeds("attachment://" + filename)
        attachments = [a for a in fresh.attachments
                       if a.filename != "novus-animated-banner.gif"
                       and not a.filename.startswith("novus-rsn-verification.")]
        await fresh.edit(
            content=None, embeds=expected,
            attachments=[*attachments, discord.File(io.BytesIO(data), filename=filename)],
            view=VerifyView(self), allowed_mentions=discord.AllowedMentions.none(),
        )
        fresh = await channel.fetch_message(message.id)
        restored_image = verified_chatbox_attachment(fresh)
        if (fresh.author.id != self.bot.user.id or fresh.webhook_id
                or not restored_image
                or not welcome_panel_matches(fresh, welcome_panel_embeds(restored_image))):
            raise ValueError("Welcome panel chatbox readback mismatch")
        logger.info("Native welcome panel and chatbox verified panel=%s", fresh.id)

    async def ensure_panel(self, force=False):
        # Reuse the same panel across restarts; update its contents in place.
        async with self.panel_lock:
            if self.panel_checked and not force:
                return
            guild = self.bot.get_guild(NOVUS_GUILD_ID)
            if guild is None:
                return
            channels = [c for c in guild.text_channels if c.id == 1533538493714792539]
            if len(channels) != 1:
                logger.warning("Verification panel: expected one welcome-and-verify channel, found %s", len(channels))
                return
            channel = channels[0]
            conn = sqlite3.connect("wom_multi.db")
            try:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS verification_panels "
                    "(guild_id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL, message_id INTEGER NOT NULL)"
                )
                row = conn.execute(
                    "SELECT channel_id, message_id FROM verification_panels WHERE guild_id = ?",
                    (guild.id,),
                ).fetchone()
                message = None
                if row and row[0] == channel.id:
                    try:
                        message = await channel.fetch_message(row[1])
                    except discord.NotFound:
                        pass
                if message is None:
                    # Recover if the bot posted but restarted before the database commit.
                    async for candidate in channel.history(limit=100):
                        if candidate.author.id != self.bot.user.id:
                            continue
                        if any(
                            getattr(component, "custom_id", None) == "novus:verify:rsn:v1"
                            for action_row in candidate.components
                            for component in action_row.children
                        ):
                            message = candidate
                            break
                old_panel = None
                if message is not None:
                    if message.author.id != self.bot.user.id:
                        raise RuntimeError("Saved verification panel is not owned by Novus Sync")
                    if not any(
                        getattr(component, "custom_id", None) == "novus:verify:rsn:v1"
                        for action_row in message.components
                        for component in action_row.children
                    ):
                        raise RuntimeError("Saved message is not a verification panel")
                    if message.embeds and any((e.title or "").endswith("RSN Verification") for e in message.embeds):
                        newer_messages=[]
                    else:
                        newer_messages=[m async for m in channel.history(limit=100, after=message, oldest_first=False)]
                    for newer in newer_messages:
                        if newer.author.id != self.bot.user.id and self.is_welcome_post(newer):
                            old_panel = message
                            message = None
                            break
                if message is None:
                    message = await channel.send(view=VerifyView(self))
                else:
                    # Avoid rewriting an already correct panel on every reconnect.
                    components=[c for r in message.components for c in r.children]
                    if (message.content or len(components)!=1
                            or getattr(components[0],"custom_id",None)!="novus:verify:rsn:v1"
                            or components[0].style!=discord.ButtonStyle.success):
                        await message.edit(content=PANEL_TEXT, view=VerifyView(self))
                conn.execute(
                    "INSERT OR REPLACE INTO verification_panels (guild_id, channel_id, message_id) VALUES (?, ?, ?)",
                    (guild.id, channel.id, message.id),
                )
                conn.commit()
                self.panel_message_id = message.id
                self.panel_channel_id = channel.id
                self.panel_checked = True
                if old_panel is not None:
                    try:
                        await old_panel.delete()
                    except discord.NotFound:
                        pass
                logger.info("Novus verification panel ready: %s/%s", channel.id, message.id)
                try:
                    await self.migrate_welcome_panel(channel,message)
                except Exception:
                    logger.exception("Native welcome migration withheld; existing verification remains available")
            except Exception:
                logger.exception("Could not publish Novus verification panel")
            finally:
                conn.close()

    @app_commands.command(name="approve", description="Approve a member and update their server roles.")
    @app_commands.describe(member="The applicant to approve")
    @app_commands.guild_only()
    async def approve(self, interaction: discord.Interaction, member: discord.Member):
        if (getattr(interaction.channel,"topic",None) or "").startswith("novus-native-ticket:"):
            return await notice(interaction,False,"Native ticket pilot: real membership grants are disabled.",ephemeral=True)
        import os
        if os.getenv("CP_MEMBERSHIP_APPROVAL_ENABLED") == "true":
            return await notice(interaction,False,"Use the verified application ticket approval to complete ranking-enabled membership.",ephemeral=True)
        guild = interaction.guild
        if guild is None or guild.id != NOVUS_GUILD_ID:
            await notice(interaction, False, "This command is only available in Novus.", ephemeral=True)
            return
        staff_ids = set(NOVUS_COMMAND_ROLE_IDS) | {1532829195657285843}
        if not any(r.id in staff_ids for r in interaction.user.roles):
            await notice(interaction, False, "Only Founder, Council, Moderators and Trial Moderators can approve members.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        delivery=""
        try:
            application=self.bot.get_cog("ApplicationCog")
            linked=await application.approve_from_command(interaction,member) if application else None
            if linked is None:
                member, already, logged = await self.approve_member(guild, interaction.user, member)
            else:
                member, already, logged, delivery=linked
        except ValueError as exc:
            await notice(interaction, True, str(exc), ephemeral=True)
            return
        except discord.HTTPException:
            logger.exception("Approval failed for %s", member.id)
            await notice(interaction, True, "Could not complete approval. Please check roles and retry; some changes may already have applied.", ephemeral=True)
            return
        message = f"{member.mention} is approved. Existing ranks and Verified are preserved. WOM linking and tenure are handled by the existing sync."
        if not logged:
            message += " Staff log could not be sent."
        message += delivery
        await notice(interaction, True, message, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    async def approve_member(self, guild, actor, member, *, pathway=None, pathway_verified=False, authorize_transition=None, trial_evidence=None):
        """Shared role transition for application ticket approval."""
        staff_ids = set(NOVUS_COMMAND_ROLE_IDS) | {1532829195657285843}
        if guild.id != NOVUS_GUILD_ID or not any(r.id in staff_ids for r in actor.roles):
            raise ValueError("Only authorized Novus staff may approve members.")
        if member.bot:
            raise ValueError("You cannot approve a bot.")
        full = unique_role(guild, "Member")
        # Separate launch switch; legacy approvals remain unchanged until activation.
        import os
        ranking_enabled = os.getenv("CP_MEMBERSHIP_APPROVAL_ENABLED") == "true"
        entry_rank = unique_role(guild, "Duellist" if ranking_enabled else "Squire")
        trial = unique_role(guild, "Trial Member")
        verified = unique_role(guild, "Verified")
        friend = guild.get_role(CLAN_FRIEND_ROLE_ID)
        if friend is None:
            raise ValueError("Clan Friend role is not configured.")
        async with self.lock(member):
            member = await guild.fetch_member(member.id)
            if verified not in member.roles:
                raise ValueError("This applicant must complete /rsn first.")
            already = full in member.roles
            was_trial = trial in member.roles
            graduation_episode=None
            if was_trial:
                try:
                    with sqlite3.connect("wom_multi.db",timeout=15) as conn:
                        saved=conn.execute("SELECT episode_id FROM trial_analytics_episodes WHERE guild_id=? AND discord_id=? AND ended_at IS NULL",(guild.id,member.id)).fetchall()
                        if len(saved)==1:graduation_episode=saved[0][0]
                except sqlite3.Error:
                    logger.exception("Trial graduation episode lookup failed member=%s",member.id)
            if ranking_enabled and was_trial != (trial_evidence is not None):
                raise ValueError("Trial membership changed. Refresh the application review.")
            if ranking_enabled and was_trial:
                from trial_cp_projection_client import projection_provider
                from trial_cp_notice import require_graduation_projection
                from cogs.trial_kc_eligibility_cog import episode
                if not pathway or pathway_verified is not True:
                    raise ValueError("Verified trial pathway completion is required.")
                provider = projection_provider()
                tc = self.bot.get_cog("TrialKCEligibilityCog")
                if graduation_episode is None or provider is None or tc is None:
                    raise ValueError("Trial CP verification unavailable.")
                if trial_evidence.get("episode_id") != graduation_episode:
                    raise ValueError("Trial episode changed. Refresh the application review.")
                projection = await provider(member.id, graduation_episode)
                # The deadline can change while the CP transport is in flight.
                # Never use a cached application card or previous episode.
                current = await guild.fetch_member(member.id)
                if {r.id for r in current.roles} != {r.id for r in member.roles}:
                    raise ValueError("Applicant roles changed. Refresh the application review.")
                current_pathway, start, deadline = await tc.trial_timing(guild,current)
                row = episode(current.id)
                now = datetime.datetime.now(datetime.timezone.utc)
                if not row or row["episode_id"] != graduation_episode or not start or not deadline or not start <= now < deadline:
                    raise ValueError("Verified current trial window required.")
                require_graduation_projection(trial_evidence,discord_id=current.id,
                    episode_id=graduation_episode,pathway=current_pathway,deadline=deadline,
                    projection=projection,now=int(now.timestamp()))
                member = current
            add = []
            if not already:
                add.append(full)
            existing_tenure = {r.id for r in member.roles} & TENURE_IDS
            # A retry may find Member already added while Trial/Squire remain.
            # Never remove a higher tenure rank or downgrade an existing member.
            squire_id = ROLE_IDS["squire"]
            upgrade_squire = (ranking_enabled and (not already or was_trial)
                              and squire_id in existing_tenure
                              and existing_tenure <= {squire_id, entry_rank.id})
            if not existing_tenure or (upgrade_squire and entry_rank.id not in existing_tenure):
                add.append(entry_rank)
            remove = [r for r in (friend, trial) if r in member.roles]
            if upgrade_squire:
                remove.extend(r for r in member.roles if r.id == ROLE_IDS["squire"])
            if ranking_enabled:
                if authorize_transition is None:
                    raise ValueError("Verified application ticket approval required.")
                # One Discord role edit avoids an intermediate mixed Member/Trial
                # state that would invalidate the CP projection or close the episode.
                target={r.id:r for r in member.roles if r.id!=guild.id and r not in remove}
                target.update({r.id:r for r in add})
                required={full.id,verified.id} | (set(target)&TENURE_IDS)
                forbidden={trial.id,friend.id}
                if upgrade_squire:
                    forbidden.add(squire_id)
                authorize_transition(graduation_episode,required,forbidden,already)
                if add or remove:
                    await member.edit(roles=list(target.values()),reason=f"Novus approval by {actor.id}")
                confirmed = await guild.fetch_member(member.id)
                confirmed_ids = {r.id for r in confirmed.roles}
                if not required<=confirmed_ids or forbidden&confirmed_ids:
                    raise ValueError("Membership role transition could not be confirmed. Staff review required.")
                member = confirmed
            else:
                if add:
                    await member.add_roles(*add, reason=f"Novus approval by {actor.id}")
                if remove:
                    await member.remove_roles(*remove, reason=f"Novus approval by {actor.id}")
            if graduation_episode is not None:
                try:
                    confirmed=await guild.fetch_member(member.id)
                    if full in confirmed.roles and trial not in confirmed.roles:
                        with sqlite3.connect("wom_multi.db",timeout=15) as conn:
                            conn.execute("CREATE TABLE IF NOT EXISTS trial_graduation_hub_delivery (episode_id INTEGER PRIMARY KEY, applicant_id INTEGER NOT NULL, approved_at TEXT NOT NULL, message_id INTEGER)")
                            conn.execute("INSERT OR IGNORE INTO trial_graduation_hub_delivery (episode_id,applicant_id,approved_at) VALUES (?,?,?)",(graduation_episode,member.id,datetime.datetime.now(datetime.timezone.utc).isoformat()))
                except (sqlite3.Error,discord.HTTPException):
                    logger.exception("Could not queue confirmed trial graduation member=%s",member.id)
        logged = await self.log_approval(guild, actor, member, already, was_trial=was_trial, pathway=pathway)
        return member, already, logged


async def setup(bot):
    cog = VerifyCog(bot)
    await bot.add_cog(cog)
    bot.add_view(VerifyView(cog))
