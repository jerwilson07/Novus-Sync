"""Private Dink enrollment interaction adapter; not registered in production."""
import asyncio
import logging
import time
from dink_feed_registry import build_feed_snapshot, authorize_enrollment
from novus_roles import GUILD_ID
from discord import AllowedMentions

log = logging.getLogger(__name__)

async def enroll(interaction, *, account, rotate, pilot_users, load_evidence, redeem, key):
    """Dependencies are injected; no production command or transport is enabled here.

    load_evidence(guild) must fetch the current WOM group and link rows, returning
    (group, primary_links, alt_links, observed_at). redeem must be the authenticated
    private Apex transport. Only this interaction's user may receive credentials.
    """
    actor = getattr(interaction.user, "id", None)
    guild = interaction.guild
    if (guild is None or interaction.guild_id != GUILD_ID or guild.id != GUILD_ID
            or type(actor) is not int or actor not in pilot_users
            or getattr(interaction.user, "bot", False)):
        await interaction.response.send_message("Dink pilot enrollment is unavailable.", ephemeral=True)
        return False
    if not isinstance(account, str) or not account.strip() or len(account) > 12 or type(rotate) is not bool:
        await interaction.response.send_message("Select your linked RuneScape account.", ephemeral=True)
        return False
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        group, primary, alts, observed = await asyncio.wait_for(load_evidence(guild), timeout=10)
        primary, alts = list(primary), list(alts)
        now = int(time.time())
        snapshot = build_feed_snapshot(group, primary, alts, guild, now=now)
        from common import sanitize_rsn
        name = sanitize_rsn(account).casefold()
        matching = [row["wom_id"] for row in snapshot["accounts"] if row["rsn"] == name]
        if len(matching) != 1:
            raise ValueError("Account unavailable")
        raw, signature = authorize_enrollment(group, primary, alts, guild,
            actor_id=actor, wom_id=matching[0], observed_at=observed, key=key,
            rotate=rotate, now=now)
        setup = await asyncio.wait_for(redeem(raw, signature, actor_id=actor), timeout=15)
        url = setup["webhook_url"]
        if not isinstance(url, str) or not url.startswith("https://") or any(c.isspace() for c in url):
            raise ValueError("Invalid private setup response")
        await interaction.followup.send(
            "**NOVUS | Dink Setup**\nCopy your private URL into Dink. Keep your other destinations unchanged.\n"
            + url + "\nNever share this URL. Rotate it if exposed.",
            ephemeral=True, suppress_embeds=True, allowed_mentions=AllowedMentions.none())
        return True
    except Exception as exc:
        # Never log exception messages, URLs, signed assertions, or credentials.
        log.warning("Dink pilot enrollment withheld: %s", type(exc).__name__)
        await interaction.followup.send("Dink setup could not be completed. If a credential was issued but lost, request explicit rotation.",
            ephemeral=True, allowed_mentions=AllowedMentions.none())
        return False
